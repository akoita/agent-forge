import unittest

from app import health, index


class TestApp(unittest.TestCase):
    def test_index(self) -> None:
        body, code = index()
        self.assertEqual(code, 200)
        self.assertIn("Hello", body)

    def test_health_ok(self) -> None:
        body, code = health()
        self.assertEqual(code, 200)
        self.assertEqual(body, {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
