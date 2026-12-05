import unittest

from connect_db import get_database_identity


class DatabaseConnectionTest(unittest.TestCase):
    def test_connects_to_the_health_approval_database(self):
        database, _ = get_database_identity()
        self.assertEqual(database, "health_approval")


if __name__ == "__main__":
    unittest.main()
