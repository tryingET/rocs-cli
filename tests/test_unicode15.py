"""Python 3.14 must not reinterpret a Unicode-15 semantic protocol."""

import platform
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from rocs_cli import semantic_protocol as discovery
from rocs_cli import semantic_router_protocol as router
from rocs_cli.discovery import DiscoveryError, _runtime_check, development_tool_identity


class UnicodeProtocolTests(unittest.TestCase):
    def test_assignment_normalization_and_folding_are_frozen(self) -> None:
        # Outlined A now compatibility-decomposes; ram's horn now folds;
        # the CJK extension now counts as letters. None did so in 15.0.
        for new in ("\U0001ccd6", "\ua7cb", "\U0002ebf0"):
            with self.subTest(point=hex(ord(new))):
                raw = f"A{new}A"
                self.assertEqual(discovery.normalize_lexical(raw), f"a{new}a")
                self.assertEqual(discovery.lexical_tokens(raw), ["a"])
                self.assertEqual(router.route_tokens(raw), ["a", "a"])
        self.assertEqual(
            discovery.normalize_lexical("  Straße\tE\u0301\u001c\u1100\u1161 \ufb03 "),
            "strasse é 가 ffi",
        )

    def test_unassigned_characters_remain_distinct_normalization_barriers(self) -> None:
        from rocs_cli.unicode15 import normalize

        for raw in ("A\u0897\u0301", "\U000105d2\u0307", "E\U0001ccd6\u0301"):
            self.assertEqual(normalize("NFC", raw), raw)
        self.assertEqual(normalize("NFC", "E\u0301\u0897E\u0301"), "É\u0897É")

    def test_tables_match_independent_router_verifier(self) -> None:
        from rocs_cli import _unicode15_data

        verifier = Path(__file__).with_name("verify_semantic_router_golden.mjs").read_text("utf-8")
        tables = dict(re.findall(r'const (\w+15) = unpack\("([^"]+)"\);', verifier))
        self.assertEqual(set(tables), {"ASSIGNED15", "LETTER_NUMBER15", "CASEFOLD15"})
        for name, encoded in tables.items():
            self.assertEqual(encoded, getattr(_unicode15_data, name))

    def test_archived_interpreter_cannot_execute(self) -> None:
        with (
            patch("rocs_cli.discovery.sys.version_info", (3, 12, 12)),
            self.assertRaises(DiscoveryError) as caught,
        ):
            _runtime_check()
        self.assertEqual(caught.exception.kind, "incompatible")

    def test_live_and_archived_identities(self) -> None:
        identity = development_tool_identity(manifest_digest="sha256:" + "a" * 64)
        self.assertEqual(identity["python_version"], platform.python_version())
        self.assertEqual(identity["unicode_data"], "15.0.0")
        for protocol in (discovery, router):
            archived = protocol.load_protocol_schema()
            self.assertEqual(protocol.validate_definition(identity, "toolIdentity"), [])
            for version, valid in (
                ("3.12.0", True),
                ("3.13.7", False),
                ("3.14.x", False),
                ("3.14.10\n", False),
            ):
                sample = dict(identity, python_version=version)
                issues = protocol.validate_definition(sample, "toolIdentity")
                self.assertEqual(not issues, valid)
            self.assertEqual(protocol.load_protocol_schema(), archived)
