import json
import os
import shutil
import sys
import tempfile
import unittest

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server")
sys.path.insert(0, SERVER)
sys.path.insert(0, os.path.join(SERVER, "..", "scripts"))


class Dashboard(unittest.TestCase):
    """Render the page over the demo fleet: every row type (online, silent, exit event) must come out."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cfg = {"token": "t", "db_path": os.path.join(cls.tmp, "fleet.db")}
        cls.cfg_path = os.path.join(SERVER, "config.json")
        cls.saved = None
        if os.path.exists(cls.cfg_path):
            with open(cls.cfg_path, encoding="utf-8") as f:
                cls.saved = f.read()
        with open(cls.cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        import demo_data
        demo_data.main(cfg["db_path"])
        import server
        cls.server = server

    @classmethod
    def tearDownClass(cls):
        cls.server.CONN.close()
        if cls.saved is None:
            os.remove(cls.cfg_path)
        else:
            with open(cls.cfg_path, "w", encoding="utf-8") as f:
                f.write(cls.saved)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_render(self):
        page = self.server.render_dashboard()
        for vm in ("VM-01", "VM-02", "VM-03", "VM-04"):
            self.assertIn(vm, page)
        self.assertIn("silent", page)
        self.assertIn("0xc0000005", page)


if __name__ == "__main__":
    unittest.main()
