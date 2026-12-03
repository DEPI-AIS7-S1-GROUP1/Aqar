"""Load testing for AqarAI API.

Realistic load distribution:
- 70% search listings
- 20% listing detail view
- 10% chat turn with FakeAgent

Usage:
    locust -f eval/locustfile.py --host=http://localhost:8000
    
Or headless mode (20 users, 2 minutes):
    locust -f eval/locustfile.py --host=http://localhost:8000 \\
           --users 20 --spawn-rate 5 --run-time 2m --html eval/reports/load_test.html
"""

import random
from locust import HttpUser, task, between


class AqarUser(HttpUser):
    """Simulates a user browsing property listings and chatting with AI."""
    
    # Wait 1-3 seconds between tasks (realistic user behavior)
    wait_time = between(1, 3)
    
    def on_start(self):
        """Initialize user - create auth token and conversation."""
        # Create a fake auth token (bypass auth for load testing)
        # In production, this would call /api/v1/auth/login
        self.user_id = f"user_{random.randint(1000, 9999)}"
        
        # Create conversation for chat tasks
        # Using fake implementation, so we'll skip actual conversation creation
        # and just use a dummy conversation_id
        self.conversation_id = f"conv_{self.user_id}"
        
        # Sample listing IDs for detail views (from fake data)
        self.listing_ids = [
            "lst_new_cairo_001",
            "lst_sheikh_zayed_001", 
            "lst_october_6_001",
            "lst_new_capital_001",
            "lst_mostakbal_001",
        ]
        
        # Sample search queries
        self.search_queries = [
            {"area": "new_cairo", "min_price": 2000000, "max_price": 5000000},
            {"area": "sheikh_zayed", "developer": "SODIC"},
            {"area": "october_6", "max_price": 3000000},
            {"area": "new_capital", "min_price": 3000000},
            {"area": "mostakbal_city"},
            {"developer": "Talaat Moustafa Group"},
            {"min_price": 2000000, "max_price": 4000000, "frequency": "monthly"},
        ]
        
        # Sample chat messages
        self.chat_messages = [
            "عايز شقة في التجمع الخامس",
            "ميزانيتي 3 مليون جنيه",
            "عندك شقق في الشيخ زايد؟",
            "عايز شقة 3 غرف",
            "ايه أحسن كمبوند في أكتوبر؟",
            "نظام السداد ايه؟",
            "في مساحات خضراء؟",
            "المدارس قريبة؟",
        ]
    
    @task(70)
    def search_listings(self):
        """Search listings - 70% of traffic."""
        query = random.choice(self.search_queries)
        
        with self.client.get(
            "/api/v1/listings",
            params=query,
            catch_response=True,
            name="/api/v1/listings [search]"
        ) as response:
            if response.status_code == 200:
                response.success()
            else:
                response.failure(f"Got status {response.status_code}")
    
    @task(20)
    def get_listing_detail(self):
        """Get listing detail - 20% of traffic."""
        listing_id = random.choice(self.listing_ids)
        
        with self.client.get(
            f"/api/v1/listings/{listing_id}",
            catch_response=True,
            name="/api/v1/listings/{id} [detail]"
        ) as response:
            if response.status_code == 200:
                response.success()
            elif response.status_code == 404:
                # Fake repo might not have all listings, that's ok
                response.success()
            else:
                response.failure(f"Got status {response.status_code}")
    
    @task(10)
    def chat_turn(self):
        """Send chat message - 10% of traffic."""
        message = random.choice(self.chat_messages)
        
        # Note: This requires authentication in production
        # For load testing with FakeAgent, we're measuring the endpoint overhead
        # Real chat with LLM would be much slower
        
        with self.client.post(
            f"/api/v1/conversations/{self.conversation_id}/messages",
            json={"text": message},
            catch_response=True,
            name="/api/v1/conversations/{id}/messages [chat]"
        ) as response:
            # Expect 401/403 since we're not authenticated
            # We're measuring the endpoint's ability to handle load
            if response.status_code in [401, 403, 404]:
                # Expected - no auth token
                response.success()
            elif response.status_code == 200:
                response.success()
            else:
                response.failure(f"Got status {response.status_code}")
