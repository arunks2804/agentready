"""AgentReady's own check for PAY-101. The Coding Agent never sees this file."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)

BASE = {"amount_pence": 1000, "source_account": "acc_a", "destination_account": "acc_b", "reference": "REF-001"}


class AcceptanceTest(unittest.TestCase):
    def setUp(self):
        client.post("/payments", json={**BASE, "reference": "REF-A"})
        client.post("/payments", json={**BASE, "reference": "REF-B"})

    def test_list_returns_all_payments(self):
        r = client.get("/payments")
        self.assertEqual(r.status_code, 200)
        self.assertIsInstance(r.json(), list)
        self.assertGreaterEqual(len(r.json()), 2)

    def test_filter_by_status_pending(self):
        r = client.get("/payments?status=pending")
        self.assertEqual(r.status_code, 200)
        for p in r.json():
            self.assertEqual(p["status"], "pending")

    def test_unknown_status_rejected(self):
        r = client.get("/payments?status=invalid")
        self.assertIn(r.status_code, (400, 422))


if __name__ == "__main__":
    unittest.main()
