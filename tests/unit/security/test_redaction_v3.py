"""Version 3 behavior on the shapes found by the eval audit and the security review of its draft."""

import pytest

from faultline.security.redaction import PRIVATE_KEY_MARKER, REDACTED, redactor

PEM_BEGIN = "-----" + "BEGIN"  # split so the private key hook does not fire
V3 = redactor("3")
BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7" * 1


@pytest.mark.parametrize(
    "text",
    [
        "api key: abc123XYZ9Qq", "access key = Zx81Lp09Aw", "secret key: s3cr3tValue9",
        'password "hunter2X9"', "password 'hunter2X9'", "password `hunter2X9`",
        "password P@ssw0rd!", "password Pa$$w0rd12", "credentials admin:S3cretPass",
        "auth_token 9f86d081884c7d659a2feaa0c55ad015", "Authorization: Token XO0tDLmcrNSos2jQ0iQtb",
        "glpat-abcdefghij0123456789",
    ],
)  # fmt: skip
def test_secrets_in_context_are_masked(text: str) -> None:
    out = V3.text(text)
    for secret in ("abc123XYZ9Qq", "Zx81Lp09Aw", "s3cr3tValue9", "hunter2X9", "P@ssw0rd",
                   "Pa$$w0rd12", "S3cretPass", "9f86d081", "XO0tDLmc", "glpat-abc"):  # fmt: skip
        assert secret not in out


@pytest.mark.parametrize(
    "text",
    [
        "connecting to auth 10.0.3.17:8080", "auth-service v1.2.3-rc1 ready",
        "llm call done token_count 12345678", "auth 2026-09-27T12:15:00Z",
        "token 1727438100000 issued",
        "password PasswordPolicyValidator failed", "token refresh scheduled in 30s",
        "integrity sha256-" + "A" * 43 + "=", "Content-MD5: rL0Y20zC+Fzt72VPzMSk2A==",
    ],
)  # fmt: skip
def test_ordinary_values_after_secret_words_are_kept(text: str) -> None:
    assert V3.text(text) == text


def test_a_terminated_pem_block_is_masked_whole() -> None:
    text = (
        f"key\n{PEM_BEGIN} RSA PRIVATE KEY-----\n{BODY}\nshort==\n-----END RSA PRIVATE KEY-----\nok"
    )
    assert V3.text(text) == f"key\n{PRIVATE_KEY_MARKER}\nok"


def test_an_unterminated_begin_line_does_not_hide_the_rest_of_the_value() -> None:
    planted = (
        f'{{"msg": "login failed for user {PEM_BEGIN} PRIVATE KEY-----", "src_ip": "203.0.113.9"}}'
    )
    out = V3.text(planted)
    assert PRIVATE_KEY_MARKER in out
    assert '"src_ip": "203.0.113.9"' in out


def test_an_unterminated_block_still_masks_its_body() -> None:
    out = V3.text(f"{PEM_BEGIN} PRIVATE KEY-----\n{BODY}\n{BODY}")
    assert BODY not in out


def test_the_private_key_marker_is_not_split_by_the_key_rule() -> None:
    text = f"private_key: {PEM_BEGIN} EC PRIVATE KEY-----\nAAAA\n-----END EC PRIVATE KEY-----"
    out = V3.text(text)
    assert "KEY]" not in out.replace(PRIVATE_KEY_MARKER, "").replace(REDACTED, "")


def test_a_secret_glued_to_a_digest_prefix_is_not_exempt() -> None:
    glued = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xYz1"  # not the length of any digest
    assert glued not in V3.text(f"value sha256-{glued} end")


TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
UUID = "550e8400-e29b-41d4-a716-446655440000"


def test_a_planted_begin_and_end_pair_hides_nothing_between_them() -> None:
    """Security re-review of version 3, finding 2: END counts only right after a PEM body."""
    planted = (
        f'{{"user": "{PEM_BEGIN} PRIVATE KEY-----", "src_ip": "203.0.113.9", "status": 500,'
        ' "ua": "-----END PRIVATE KEY-----"}'
    )
    out = V3.text(planted)
    assert '"src_ip": "203.0.113.9", "status": 500' in out
    assert "-----END PRIVATE KEY-----" in out


@pytest.mark.parametrize(
    "text",
    [
        f"{PEM_BEGIN} RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,"
        f"0123456789ABCDEF0123456789ABCDEF\n\n{BODY}\n-----END RSA PRIVATE KEY-----",
        f"{PEM_BEGIN} private key-----\n{BODY}",
        f"{PEM_BEGIN} PGP PRIVATE KEY BLOCK-----\nVersion: GnuPG v2\n\n{BODY}\nabc\n=Ab12\n"
        "-----END PGP PRIVATE KEY BLOCK-----",
        f"{PEM_BEGIN} PRIVATE KEY-----\\n{BODY}\\n-----END PRIVATE KEY-----",
    ],
)
def test_encrypted_pgp_lowercase_and_escaped_blocks_are_masked(text: str) -> None:
    assert V3.text(text) == PRIVATE_KEY_MARKER


@pytest.mark.parametrize(
    "text",
    [
        f"auth {TRACE_ID}", "auth-service 00f067aa0ba902b7", f"auth trace_id={TRACE_ID}",
        f"auth {UUID}", f"auth k8s.pod.uid={UUID}", "auth http://payment:8080/charge",
        "auth /api/v1/users/12345678/orders", "auth latency=123.45ms", "auth grpc.status_code=14",
        "auth HTTP/1.1", "auth AdServiceHighCpu", "token 27/Sep/2026:12:15:00",
        "token issued_at=1727438100 exp=1727441700", "auth failed for user bob",
        "token_span 00f067aa0ba902b7", "Content-MD5: rL0Y20zC+Fzt72VPzMSk2A==",
    ],
)  # fmt: skip
def test_investigation_evidence_after_secret_words_is_kept(text: str) -> None:
    """Security re-review of version 3, finding 3."""
    assert V3.text(text) == text


def test_an_unknown_authorization_scheme_word_is_not_treated_as_a_scheme() -> None:
    text = "authorization: ok 2026-09-27T12:00:00Z"
    assert V3.text(text) == redactor("2").text(text)


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("password Summer2024", "Summer2024"), ("password hunter22", "hunter22"),
        ("password letmein123", "letmein123"), ("password p4ssw0rd", "p4ssw0rd"),
        ("credentials=admin:hunter22", "hunter22"), ("credentials admin:hunter22", "hunter22"),
        ("creds: admin:hunter22", "hunter22"),
        ("hash sk_live_aB3dE5fG7hJ9kL1mN2pQ4rS6tU8x", "aB3dE5"),
        ("stripe rehash sk_live_aB3dE5fG7hJ9kL1mN2pQ4rS6tU8x", "aB3dE5"),
        ("hash: aB3dE5fG7hJ9kL1mN2pQ4rS6tU8xY", "aB3dE5"),
        ("checksum=aB3dE5fG7hJ9kL1mN2pQ4rS6tU8xY", "aB3dE5"),
        ("password" + " " * 20 + "S3cr3t!Pass", "S3cr3t"), ("password\tS3cr3t!Pass", "S3cr3t"),
        ("password\nS3cr3t!Pass", "S3cr3t"), ("password\\nS3cr3t!Pass", "S3cr3t"),
        ("password (S3cr3t!Pass)", "S3cr3t"), ("password [S3cr3t!Pass]", "S3cr3t"),
        ("password {S3cr3t!Pass}", "S3cr3t"),
        ("password S3cr3t!Pass" + "x" * 4090 + "TAILSECRET!9zz", "TAILSECRET"),
        ("auth_header S3cr3t!Pass", "S3cr3t"), ("authorization_header S3cr3t!Pass", "S3cr3t"),
        ("userPassword S3cr3t!Pass", "S3cr3t"), ("auth=S3cr3t!Pass", "S3cr3t"),
    ],
)  # fmt: skip
def test_secrets_found_by_the_security_re_review_are_masked(text: str, secret: str) -> None:
    """Security re-review of version 3, findings 4 to 9."""
    assert secret not in V3.text(text)
