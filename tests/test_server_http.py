import unittest

from app.server import CockpitServer, Handler, _CLIENT_GONE


class ClientGoneTests(unittest.TestCase):
    def test_connection_reset_is_treated_as_client_gone(self):
        self.assertTrue(issubclass(ConnectionResetError, BaseException))
        self.assertIn(ConnectionResetError, _CLIENT_GONE)
        self.assertIn(BrokenPipeError, _CLIENT_GONE)

    def test_server_uses_daemon_request_threads(self):
        self.assertTrue(CockpitServer.daemon_threads)
        self.assertTrue(CockpitServer.allow_reuse_address)
        self.assertTrue(callable(Handler.handle))


if __name__ == "__main__":
    unittest.main()
