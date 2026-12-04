import unittest

from connect_db import get_database_identity


class DatabaseConnectionTest(unittest.TestCase):
    def test_connects_to_the_health_approval_database(self):
        self.assertEqual(get_database_identity(), ("health_approval", "health_approval_app"))


if __name__ == "__main__":
    unittest.main()
