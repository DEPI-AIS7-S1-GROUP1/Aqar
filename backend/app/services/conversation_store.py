"""Real ConversationStore implementation.

Provides database-backed conversation and message persistence.
"""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, status
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from app.contracts import ChatMessage, MessageRole, Mode, SourceRef
from app.core.db import get_session

logger = logging.getLogger(__name__)


class RealConversationStore:
    """Database-backed conversation store."""

    def __init__(self, db: Session):
        self.db = db

    def create(self, user_id: str) -> str:
        """Create a new conversation for the given user.
        
        Args:
            user_id: ID of the user who owns this conversation
            
        Returns:
            conversation_id: Newly created conversation ID
        """
        conversation_id = f"conv_{uuid.uuid4().hex[:16]}"
        now = datetime.now(UTC)
        
        self.db.execute(
            sql_text("""
                INSERT INTO conversations (conversation_id, user_id, mode, version, created_at, updated_at)
                VALUES (:conversation_id, :user_id, :mode, :version, :created_at, :updated_at)
            """),
            {
                "conversation_id": conversation_id,
                "user_id": user_id,
                "mode": Mode.AI_ACTIVE.value,
                "version": 0,
                "created_at": now,
                "updated_at": now,
            }
        )
        self.db.commit()
        
        logger.info(f"Created conversation {conversation_id} for user {user_id}")
        return conversation_id

    def get_or_create(self, user_id: str) -> tuple[str, bool]:
        """The customer's open conversation, or a new one: (conversation_id, created).

        Two POST /conversations at once (React runs the chat page's effect twice in dev)
        created two conversations. A per-user advisory lock, held until this transaction
        ends, makes the second call wait and then reuse the first one's conversation.
        """
        self.db.execute(sql_text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                        {"key": f"conversation-create:{user_id}"})
        row = self.db.execute(
            sql_text("""
                SELECT conversation_id FROM conversations
                WHERE user_id = :user_id AND mode <> :closed
                ORDER BY updated_at DESC, created_at DESC
                LIMIT 1
            """),
            {"user_id": user_id, "closed": Mode.CLOSED.value},
        ).fetchone()
        if row is not None:
            self.db.commit()  # releases the lock
            return row.conversation_id, False
        return self.create(user_id), True  # create() commits: releases the lock

    def add_message(
        self,
        conversation_id: str,
        role: MessageRole,
        text: str,
        card_listing_ids: list[str] | None = None,
        sources: list[SourceRef] | None = None,
    ) -> ChatMessage:
        """Add a message to a conversation.
        
        Args:
            conversation_id: Conversation to add message to
            role: Message role (user, ai, broker, system)
            text: Message text content
            card_listing_ids: Optional list of listing IDs for unit cards
            sources: Optional source chips of a RAG answer (None = no chips)
            
        Returns:
            ChatMessage with generated ID and timestamp
        """
        message_id = f"msg_{uuid.uuid4().hex[:16]}"
        now = datetime.now(UTC)
        sources = list(sources) if sources else None
        
        self.db.execute(
            sql_text("""
                INSERT INTO messages
                    (message_id, conversation_id, role, text, card_listing_ids, sources, created_at)
                VALUES (:message_id, :conversation_id, :role, :text, :card_listing_ids,
                        CAST(:sources AS jsonb), :created_at)
            """),
            {
                "message_id": message_id,
                "conversation_id": conversation_id,
                "role": role,
                "text": text,
                "card_listing_ids": card_listing_ids,
                "sources": json.dumps([s.model_dump() for s in sources]) if sources else None,
                "created_at": now,
            }
        )
        self.db.commit()
        
        logger.debug(f"Added {role} message {message_id} to conversation {conversation_id}")
        
        return ChatMessage(
            message_id=message_id,
            role=role,
            text=text,
            created_at=now,
            cards=[],  # Cards are built separately in API layer
            sources=sources,
        )

    def messages(
        self, conversation_id: str, after: str | None = None
    ) -> list[ChatMessage]:
        """Get messages for a conversation.
        
        Args:
            conversation_id: Conversation to retrieve messages from
            after: Optional message_id - only return messages created after this one
            
        Returns:
            List of ChatMessage objects ordered by created_at ascending
        """
        if after is None:
            result = self.db.execute(
                sql_text("""
                    SELECT message_id, role, text, card_listing_ids, sources, created_at
                    FROM messages
                    WHERE conversation_id = :conversation_id
                    ORDER BY created_at ASC
                """),
                {"conversation_id": conversation_id}
            )
        else:
            # Get messages created after the specified message
            result = self.db.execute(
                sql_text("""
                    SELECT m.message_id, m.role, m.text, m.card_listing_ids, m.sources, m.created_at
                    FROM messages m
                    WHERE m.conversation_id = :conversation_id
                      AND m.created_at > (
                          SELECT created_at FROM messages WHERE message_id = :after_id
                      )
                    ORDER BY m.created_at ASC
                """),
                {"conversation_id": conversation_id, "after_id": after}
            )
        
        messages = []
        for row in result:
            messages.append(ChatMessage(
                message_id=row.message_id,
                role=row.role,
                text=row.text,
                created_at=row.created_at,
                cards=[],  # Cards are built separately in API layer
                sources=row.sources or None,
            ))
        
        return messages

    def card_listing_ids(self, conversation_id: str) -> dict[str, list[str]]:
        """message_id -> listing ids of the unit cards shown with that message.

        The API rebuilds the cards from these ids on every read, so a reload shows
        the same cards (with prices and plans as they are now).
        """
        result = self.db.execute(
            sql_text("""
                SELECT message_id, card_listing_ids
                FROM messages
                WHERE conversation_id = :conversation_id
                  AND card_listing_ids IS NOT NULL
                  AND cardinality(card_listing_ids) > 0
            """),
            {"conversation_id": conversation_id},
        )
        return {row.message_id: list(row.card_listing_ids) for row in result}

    def get_mode(self, conversation_id: str) -> Mode:
        """Get the current mode of a conversation.
        
        Args:
            conversation_id: Conversation to check
            
        Returns:
            Current Mode enum value
            
        Raises:
            HTTPException: 404 if conversation not found
        """
        result = self.db.execute(
            sql_text("SELECT mode FROM conversations WHERE conversation_id = :conversation_id"),
            {"conversation_id": conversation_id}
        ).fetchone()
        
        if not result:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found"
            )
        
        return Mode(result.mode)

    def set_mode(self, conversation_id: str, mode: Mode) -> None:
        """Set the mode of a conversation and increment version.
        
        Args:
            conversation_id: Conversation to update
            mode: New Mode value
            
        Raises:
            HTTPException: 404 if conversation not found
        """
        now = datetime.now(UTC)
        
        result = self.db.execute(
            sql_text("""
                UPDATE conversations
                SET mode = :mode,
                    version = version + 1,
                    updated_at = :updated_at
                WHERE conversation_id = :conversation_id
            """),
            {
                "conversation_id": conversation_id,
                "mode": mode.value,
                "updated_at": now,
            }
        )
        
        if result.rowcount == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found"
            )
        
        self.db.commit()
        logger.info(f"Set conversation {conversation_id} mode to {mode.value}")


def get_conversation_store(
    db: Annotated[Session, Depends(get_session)]
) -> RealConversationStore:
    """FastAPI dependency that provides a conversation store instance.
    
    Returns:
        RealConversationStore initialized with database session
    """
    return RealConversationStore(db)

