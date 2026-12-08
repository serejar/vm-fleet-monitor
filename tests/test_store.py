import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
import store  # noqa: E402


class StoreAgentPost(unittest.TestCase):
    def setUp(self):
        self.conn = store.connect(":memory:")

    def test_requires_vm(self):
        code, _ = store.store_agent_post(self.conn, {"beat": {}})
        self.assertEqual(code, 400)

    def test_beat_updates_state_and_history(self):
        store.store_agent_post(self.conn, {"vm": "VM1", "beat": {"sys": {"cpu": 10}}}, now=1000)
        store.store_agent_post(self.conn, {"vm": "VM1", "beat": {"sys": {"cpu": 20}}}, now=1010)
        states = store.states(self.conn)
        self.assertEqual(len(states), 1)
        self.assertEqual(states[0][2]["sys"]["cpu"], 20)
        self.assertEqual(len(store.beats(self.conn, "VM1", 0)), 2)

    def test_resent_events_are_stored_once(self):
        event = {"id": "exit-app-42-1000", "ts": 1000, "kind": "exit", "proc": "app"}
        _, first = store.store_agent_post(self.conn, {"vm": "VM1", "events": [event]})
        _, again = store.store_agent_post(self.conn, {"vm": "VM1", "events": [event]})
        self.assertEqual(first["events_stored"], 1)
        self.assertEqual(again["events_stored"], 0)

    def test_same_event_id_on_two_vms_is_two_events(self):
        event = {"id": "stall-1000", "ts": 1000, "kind": "stall"}
        store.store_agent_post(self.conn, {"vm": "VM1", "events": [event]})
        _, other = store.store_agent_post(self.conn, {"vm": "VM2", "events": [event]})
        self.assertEqual(other["events_stored"], 1)

    def test_rejects_too_many_events(self):
        events = [{"id": str(i)} for i in range(store.MAX_EVENTS_PER_POST + 1)]
        code, _ = store.store_agent_post(self.conn, {"vm": "VM1", "events": events})
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
