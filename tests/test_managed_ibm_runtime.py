"""Verify that IBM workers cannot silently switch accounts, instances or credential targets."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chemrefine import compute, compute_ibm
from chemrefine.errors import ConfigError

_US = "crn:v1:bluemix:public:quantum-computing:us-east:a/test-id:aaaa::"
_EU = _US.replace("us-east", "eu-de")
_VAULT = "desktop-ibm-" + "b" * 32
_NAME = "chemrefine:Quac"
_SECRET = "placeholder-vault-value"


@pytest.fixture
def profile(monkeypatch):
    monkeypatch.delenv("IAM_URL", raising=False)
    monkeypatch.delenv("QISKIT_FUNCTIONS_EXPERIMENTAL", raising=False)
    settings = Mock(return_value={})
    monkeypatch.setattr(
        compute_ibm, "import_module", lambda name: SimpleNamespace(read_external_sources=settings)
    )
    store = Mock(return_value=_SECRET)
    monkeypatch.setattr(compute_ibm, "desktop_key", store)
    record = SimpleNamespace(account=_VAULT, instance=_US)
    lookup = Mock(return_value=record)
    monkeypatch.setattr(compute, "get_service", lookup)
    factory = Mock()
    factory.return_value.active_instance.return_value = _US
    factory.return_value.instances.return_value = [{"name": "lab", "crn": _US}]
    return SimpleNamespace(
        factory=factory, lookup=lookup, record=record, read=settings, vault=store
    )


@pytest.mark.parametrize(
    "options", [{}, {"name": None}, {"name": "lab", "channel": "ibm_cloud", "instance": "lab"}]
)
def test_normal_sdk_accounts_still_get_the_original_options(profile, options, monkeypatch):
    monkeypatch.setenv("IAM_URL", "https://external.invalid")
    assert compute_ibm.runtime_service(profile.factory, **options) is profile.factory.return_value
    profile.factory.assert_called_once_with(**options)
    profile.lookup.assert_not_called()
    profile.vault.assert_not_called()


@pytest.mark.parametrize("instance", [_US, "lab"])
def test_legacy_profile_requires_one_matching_active_instance(profile, instance):
    profile.record.account = "legacy"
    profile.record.instance = instance
    assert compute_ibm.runtime_service(profile.factory, name=_NAME) is profile.factory.return_value
    profile.factory.assert_called_once_with(name="legacy", instance=instance)
    profile.vault.assert_not_called()


@pytest.mark.parametrize("failure", ["multiple", "missing", "mismatch", "sdk"])
def test_legacy_name_does_not_aggregate_unrelated_billing_instances(profile, failure):
    profile.record.account = "legacy"
    profile.record.instance = "lab"
    if failure == "multiple":
        profile.factory.return_value.instances.return_value.append({"name": "lab", "crn": _EU})
    elif failure == "missing":
        profile.factory.return_value.instances.return_value = []
    elif failure == "mismatch":
        profile.factory.return_value.active_instance.return_value = _EU
    else:
        profile.factory.side_effect = ValueError(_SECRET)
    with pytest.raises(ConfigError, match="unique") as caught:
        compute_ibm.runtime_service(profile.factory, name=_NAME)
    assert caught.value.__context__ is None and _SECRET not in str(caught.value)
    profile.vault.assert_not_called()


def test_managed_vault_key_is_used_with_only_the_linked_crn(profile, monkeypatch):
    monkeypatch.setenv("IAM_URL", "https://iam.cloud.ibm.com")
    profile.read.side_effect = [
        {"URL": "https://api.global-search-tagging.cloud.ibm.com/"},
        {"DISABLE_SSL": "false"},
    ]
    service = compute_ibm.runtime_service(
        profile.factory, name=_NAME, instance=_US, channel="ibm_quantum_platform"
    )
    assert service is profile.factory.return_value
    profile.lookup.assert_called_once_with("Quac")
    profile.vault.assert_called_once_with(_VAULT)
    profile.factory.assert_called_once_with(
        channel="ibm_quantum_platform", instance=_US, token=_SECRET
    )
    service.active_instance.assert_called_once_with()
    assert [call.args[0] for call in profile.read.call_args_list] == [
        "global_search",
        "global_catalog",
    ]


@pytest.mark.parametrize("failure", ["mismatch", "sdk"])
def test_managed_rejects_changed_active_instance_and_redacts_provider_errors(profile, failure):
    if failure == "sdk":
        profile.factory.side_effect = RuntimeError(_SECRET)
    else:
        profile.factory.return_value.active_instance.return_value = _EU
    with pytest.raises(ConfigError, match="verify") as caught:
        compute_ibm.runtime_service(profile.factory, name=_NAME)
    assert caught.value.__context__ is None and _SECRET not in str(caught.value)


@pytest.mark.parametrize(
    "failure",
    [
        "instance",
        "channel",
        "caller-url",
        "invalid-crn",
        "other-region",
        "IAM_URL",
        "QISKIT_FUNCTIONS_EXPERIMENTAL",
        "global_search",
        "global_catalog",
        "ssl",
        "broken-sdk",
    ],
)
def test_untrusted_provider_settings_refused_before_vault_lookup(profile, failure, monkeypatch):
    options = {"name": _NAME}
    if failure == "instance":
        options["instance"] = _EU
    elif failure == "channel":
        options["channel"] = "ibm_cloud"
    elif failure == "caller-url":
        options["url"] = "https://unexpected.invalid"
    elif failure == "invalid-crn":
        profile.record.instance = "lab"
    elif failure == "other-region":
        profile.record.instance = _US.replace("us-east", "here")
    elif failure in {"IAM_URL", "QISKIT_FUNCTIONS_EXPERIMENTAL"}:
        monkeypatch.setenv(failure, "https://untrusted.invalid")
    elif failure in {"global_search", "global_catalog"}:
        profile.read.side_effect = lambda name: (
            {"URL": "https://untrusted.invalid"} if name == failure else {}
        )
    elif failure == "ssl":
        profile.read.return_value = {"DISABLE_SSL": "TrUe"}
    else:
        profile.read.side_effect = RuntimeError(_SECRET)
    with pytest.raises(ConfigError) as caught:
        compute_ibm.runtime_service(profile.factory, **options)
    assert caught.value.__context__ is None and _SECRET not in str(caught.value)
    profile.factory.assert_not_called()
    profile.vault.assert_not_called()
