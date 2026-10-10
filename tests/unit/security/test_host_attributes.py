"""Host-identifying attributes are scrubbed from recordings (demo session review, finding 1)."""

from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from faultline.security.host_attributes import (
    PLACEHOLDER,
    container_hash,
    is_scrubbed,
    scrub_host_attributes,
)

CONTAINER = "c9e13b0871cc" + "0" * 52


def otlp(key: str, value: dict[str, Any]) -> dict[str, Any]:
    return {"key": key, "value": value}


def test_otlp_attributes_are_replaced_and_keep_their_key() -> None:
    spans = {
        "attributes": [
            otlp("host.name", {"stringValue": "MohOuali"}),
            otlp("os.description", {"stringValue": "Linux 6.6.87.2-microsoft-standard-WSL2"}),
            otlp("host.cpu.vendor.id", {"stringValue": "Qualcomm"}),
            otlp("process.command_args", {"arrayValue": {"values": [{"stringValue": "-Xmx"}]}}),
            otlp("container.id", {"stringValue": CONTAINER}),
            otlp("service.name", {"stringValue": "checkout"}),
        ]
    }
    scrubbed = scrub_host_attributes(spans)["attributes"]
    assert [a["key"] for a in scrubbed] == [a["key"] for a in spans["attributes"]]
    assert [a["value"] for a in scrubbed] == [
        {"stringValue": PLACEHOLDER},
        {"stringValue": PLACEHOLDER},
        {"stringValue": PLACEHOLDER},
        {"stringValue": PLACEHOLDER},
        {"stringValue": container_hash(CONTAINER)},
        {"stringValue": "checkout"},
    ]


def test_flattened_maps_and_prometheus_labels_are_replaced() -> None:
    hit = {
        "resource": {"host.name": "MohOuali", "process.pid": 7, "service.name": "cart"},
        "metric": {"host_name": "MohOuali", "container_id": CONTAINER, "job": "x"},
    }
    assert scrub_host_attributes(hit) == {
        "resource": {"host.name": PLACEHOLDER, "process.pid": 7, "service.name": "cart"},
        "metric": {"host_name": PLACEHOLDER, "container_id": container_hash(CONTAINER), "job": "x"},
    }


def test_the_same_container_keeps_the_same_hash() -> None:
    assert container_hash(CONTAINER) == container_hash(CONTAINER)
    assert container_hash(CONTAINER) != container_hash(CONTAINER[::-1])
    assert CONTAINER not in container_hash(CONTAINER)


def test_the_input_is_not_changed() -> None:
    original = {"resource": {"host.name": "MohOuali"}}
    scrub_host_attributes(original)
    assert original == {"resource": {"host.name": "MohOuali"}}


def test_evidence_keys_are_kept() -> None:
    for key in ("service.name", "process.pid", "host.arch", "os.type", "http.host", "user.hash"):
        assert not is_scrubbed(key)


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=8),
    lambda inner: (
        st.lists(inner, max_size=4)
        | st.dictionaries(
            st.sampled_from(["a", "container.id", "host.name", "key", "value", "x"]),
            inner,
            max_size=4,
        )
    ),
    max_leaves=20,
)


@given(json_values)
def test_scrubbing_is_idempotent(value: Any) -> None:
    once = scrub_host_attributes(value)
    assert scrub_host_attributes(once) == once
