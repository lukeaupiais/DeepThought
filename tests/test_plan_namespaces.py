"""The publisher namespace that tells the project's own libraries apart."""

import unittest

from deepthought.plan_loop import namespace, own_namespaces


class NamespaceTests(unittest.TestCase):
    def test_path_modules_npm_scopes_and_bare_names(self):
        self.assertEqual(namespace("github.com/acme/lib/v2"), "github.com/acme")
        self.assertEqual(namespace("google.golang.org/grpc"), "google.golang.org/grpc")
        self.assertEqual(namespace("@acme/sdk"), "@acme")
        self.assertIsNone(namespace("requests"))
        self.assertIsNone(namespace("lodash"))

    def test_own_libraries_share_a_module_namespace(self):
        own = own_namespaces(["github.com/acme/app", "@acme/web", "app"])
        self.assertIn(namespace("github.com/acme/alerting"), own)
        self.assertIn(namespace("@acme/ui"), own)
        self.assertNotIn(namespace("google.golang.org/grpc"), own)
        self.assertNotIn(namespace("@grpc/grpc-js"), own)
        self.assertNotIn(namespace("grpcio"), own)


if __name__ == "__main__":
    unittest.main()
