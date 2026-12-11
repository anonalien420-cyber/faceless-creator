"""Provider integration state: what works, what needs a key, what is disabled.

The audit found three integrations that were quietly useless:

* Met Museum — the collection API answers HTTP 410 Gone, so every call failed
  and the provider reported "0 records", which looks identical to "no matches".
* Europeana — the code assumed the key was optional, but the endpoint returns
  HTTP 401 without one.
* Smithsonian — the code sent `api_key=` (empty); si.edu rejects that.

Each one is now either repaired (asks for the key it needs, and says so) or
explicitly disabled with a written reason. These tests lock that in, so a
"0 records" result can never again hide a broken integration.
"""

import os
import unittest
from unittest import mock

from src.orchestrator import providers


class CapabilityReportTests(unittest.TestCase):
    def test_every_provider_is_classified_ok_needs_key_or_disabled(self):
        report = providers.capability_report()
        self.assertEqual(set(report), set(providers.PROVIDERS))
        for name, state in report.items():
            self.assertIn(state["state"], ("ok", "needs_key", "disabled"), name)

    def test_the_met_is_disabled_with_a_reason_and_out_of_defaults(self):
        report = providers.capability_report()
        self.assertEqual(report["met_museum"]["state"], "disabled")
        self.assertIn("410", report["met_museum"]["reason"])
        self.assertNotIn("met_museum", providers.DEFAULT_PROVIDERS)

    def test_key_gated_providers_report_needs_key_not_silent_zero(self):
        report = providers.capability_report()
        for name in ("europeana", "smithsonian"):
            self.assertEqual(report[name]["state"], "needs_key", name)
            self.assertIn("requires", report[name]["reason"])

    def test_setting_the_key_flips_the_reported_state(self):
        with mock.patch.dict(os.environ, {"EUROPEANA_API_KEY": "free-key"}, clear=False):
            report = providers.capability_report()
        self.assertEqual(report["europeana"]["state"], "ok")

    def test_smithsonian_accepts_either_env_name(self):
        for env_name in ("SI_API_KEY", "DATA_GOV_API_KEY"):
            with mock.patch.dict(os.environ, {env_name: "k"}, clear=False):
                # The other name must not mask it.
                os.environ.pop({"SI_API_KEY": "DATA_GOV_API_KEY",
                                "DATA_GOV_API_KEY": "SI_API_KEY"}[env_name], None)
                report = providers.capability_report()
            self.assertEqual(report["smithsonian"]["state"], "ok", env_name)


class DisabledProviderBehaviourTests(unittest.TestCase):
    def test_the_met_refuses_cleanly_without_calling_the_network(self):
        with mock.patch.object(providers, "fetch_json") as fetch, \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FACELESS_ENABLE_MET_API", None)
            with self.assertRaises(providers.ProviderUnavailable) as ctx:
                providers.met_museum("any topic")
        fetch.assert_not_called()
        self.assertIn("410", str(ctx.exception))

    def test_the_met_can_be_re_enabled_for_a_retry(self):
        payload = {"objectIDs": []}
        with mock.patch.object(providers, "fetch_json", return_value=payload), \
                mock.patch.dict(os.environ, {"FACELESS_ENABLE_MET_API": "1"}):
            self.assertEqual(providers.met_museum("any topic"), [])

    def test_europeana_refuses_without_a_key_and_says_401(self):
        with mock.patch.object(providers, "fetch_json") as fetch, \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("EUROPEANA_API_KEY", None)
            with self.assertRaises(providers.ProviderUnavailable) as ctx:
                providers.europeana("any topic")
        fetch.assert_not_called()
        self.assertIn("401", str(ctx.exception))

    def test_europeana_calls_with_the_key_when_present(self):
        payload = {"items": []}
        with mock.patch.object(providers, "fetch_json", return_value=payload) as fetch, \
                mock.patch.dict(os.environ, {"EUROPEANA_API_KEY": "abc"}, clear=False):
            providers.europeana("any topic")
        self.assertIn("wskey=abc", fetch.call_args[0][0])

    def test_smithsonian_refuses_without_a_key(self):
        with mock.patch.object(providers, "fetch_json") as fetch, \
                mock.patch.dict(os.environ, {}, clear=False):
            for name in ("SI_API_KEY", "DATA_GOV_API_KEY"):
                os.environ.pop(name, None)
            with self.assertRaises(providers.ProviderUnavailable) as ctx:
                providers.smithsonian("any topic")
        fetch.assert_not_called()
        self.assertIn("api.data.gov", str(ctx.exception))

    def test_smithsonian_passes_the_key_through(self):
        with mock.patch.object(providers, "fetch_json",
                               return_value={"response": {"rows": []}}) as fetch, \
                mock.patch.dict(os.environ, {"SI_API_KEY": "secret"}, clear=False):
            providers.smithsonian("any topic")
        self.assertIn("api_key=secret", fetch.call_args[0][0])


class CollectReportsUnavailableProvidersTests(unittest.TestCase):
    """A broken provider must appear in `unavailable`, never as a silent zero."""

    def test_collect_records_the_reason_per_provider(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for name in ("EUROPEANA_API_KEY", "SI_API_KEY", "DATA_GOV_API_KEY"):
                os.environ.pop(name, None)
            outcome = providers.collect("a topic",
                                        ["europeana", "smithsonian", "met_museum"],
                                        limit=2)
        self.assertEqual(outcome["records"], [])
        self.assertEqual(set(outcome["unavailable"]),
                         {"europeana", "smithsonian", "met_museum"})
        self.assertIn("401", outcome["unavailable"]["europeana"])
        self.assertIn("api.data.gov", outcome["unavailable"]["smithsonian"])
        self.assertIn("410", outcome["unavailable"]["met_museum"])
        # And they are not reported as successful zero-result providers.
        self.assertNotIn("europeana", outcome["counts"])

    def test_defaults_contain_only_working_or_key_gated_providers(self):
        for name in providers.DEFAULT_PROVIDERS:
            self.assertNotIn(name, providers.DISABLED, name)
            self.assertIn(name, providers.PROVIDERS)


if __name__ == "__main__":
    unittest.main()
