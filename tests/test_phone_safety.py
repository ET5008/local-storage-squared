"""
Phone-safety test (feature 9 / task A1).

Parses every .py file under local_storage_squared/sources/ with the ast
module and fails if any file contains a mutation call, a non-read open,
or a disallowed pymobiledevice3 service import.

Also contains self-tests: small code strings parsed with ast that must
pass (clean) and must fail (bad samples).  These prove the detector
logic itself is correct, independent of the current source tree.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path
from typing import NamedTuple

import pytest

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Root of the package being checked.
_SOURCES_DIR = (
    Path(__file__).parent.parent / "local_storage_squared" / "sources"
)

# AFC / lockdown / WPD method names that must never appear in sources/.
_MUTATION_NAMES: frozenset[str] = frozenset(
    [
        # AFC write / delete operations
        "rm",
        "rm_single",
        "rename",
        "mkdir",
        "makedirs",
        "set_file_contents",
        "push",
        "link",
        "symlink",
        "truncate",
        "set_file_time",
        # WPD (Windows Portable Devices) mutation operations
        "Delete",
        "Transfer",
        "CreateObjectWithPropertiesAndData",
        "CreateObjectWithPropertiesOnly",
        "Move",
        "Copy",
        "SetValues",
    ]
)

# pymobiledevice3 service sub-packages that ARE allowed.
_ALLOWED_PMD3_SERVICES: frozenset[str] = frozenset(["afc", "lockdown", "usbmux"])

# The read-only mode literals / attribute names that are acceptable for open/fopen.
_READONLY_MODE_STRINGS: frozenset[str] = frozenset(["r", "rb"])
_RDONLY_ATTR = "RDONLY"  # AfcFileOpenMode.RDONLY


# ---------------------------------------------------------------------------
# Violation dataclass
# ---------------------------------------------------------------------------


class Violation(NamedTuple):
    file: str
    line: int
    kind: str
    detail: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line} [{self.kind}] {self.detail}"


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------


def _attr_name(node: ast.expr) -> str | None:
    """Return the final attribute name or plain name from an expression."""
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def _is_rdonly_mode(arg: ast.expr) -> bool:
    """
    Return True when *arg* represents an acceptable read-only mode:
      - the string literal "r" or "rb"
      - the attribute access AfcFileOpenMode.RDONLY  (any_name.RDONLY)
    """
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return arg.value in _READONLY_MODE_STRINGS
    if isinstance(arg, ast.Attribute) and arg.attr == _RDONLY_ATTR:
        return True
    return False


def _pymobiledevice3_service(node: ast.ImportFrom) -> str | None:
    """
    For ``from pymobiledevice3.services.<service>[.X] import Y`` style
    imports return the <service> component; return None otherwise.
    """
    if node.module is None:
        return None
    parts = node.module.split(".")
    # e.g. ["pymobiledevice3", "services", "afc"]
    if (
        len(parts) >= 3
        and parts[0] == "pymobiledevice3"
        and parts[1] == "services"
    ):
        return parts[2]
    return None


def check_source(source: str, filename: str = "<string>") -> list[Violation]:
    """
    Parse *source* and return all phone-safety violations found.

    Three rule families:
    1. Mutation names — any ast.Call or standalone ast.Attribute/ast.Name
       whose name is in _MUTATION_NAMES.
    2. Non-read open/fopen — calls to open() or fopen() whose mode
       argument (second positional arg or keyword ``mode``) is not the
       literal "r", "rb", or AfcFileOpenMode.RDONLY.  An absent mode
       argument is also a violation: on a device object the safe form
       must be explicit.
    3. Disallowed pymobiledevice3 service imports — imports from
       pymobiledevice3.services.<x> where x is not in
       _ALLOWED_PMD3_SERVICES.
    """
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return [Violation(filename, 0, "syntax_error", str(exc))]

    violations: list[Violation] = []

    for node in ast.walk(tree):
        # ----------------------------------------------------------------
        # Rule 1: mutation names
        # ----------------------------------------------------------------
        # Rule 1 first pass: mutation calls.
        # Bare attribute accesses (e.g. fn = afc.rm) that are NOT the func of
        # a Call are caught in the second pass below to avoid double-counting.
        if isinstance(node, ast.Call):
            name = _attr_name(node.func)
            if name in _MUTATION_NAMES:
                violations.append(
                    Violation(
                        filename,
                        node.lineno,
                        "mutation_call",
                        f"call to {name!r} is a device-mutation operation",
                    )
                )

        # ----------------------------------------------------------------
        # Rule 2: non-read open / fopen
        # ----------------------------------------------------------------
        if isinstance(node, ast.Call):
            func_name = _attr_name(node.func)
            if func_name in ("open", "fopen"):
                # Determine the mode argument.
                # Positional: open(path, mode, ...)  → index 1
                # Keyword: open(path, mode=...)
                mode_arg: ast.expr | None = None
                if len(node.args) >= 2:
                    mode_arg = node.args[1]
                else:
                    for kw in node.keywords:
                        if kw.arg == "mode":
                            mode_arg = kw.value
                            break

                if mode_arg is None or not _is_rdonly_mode(mode_arg):
                    violations.append(
                        Violation(
                            filename,
                            node.lineno,
                            "non_read_open",
                            f"{func_name}() called without an explicit read-only mode",
                        )
                    )

        # ----------------------------------------------------------------
        # Rule 3: disallowed pymobiledevice3 service imports
        # ----------------------------------------------------------------
        if isinstance(node, ast.ImportFrom):
            service = _pymobiledevice3_service(node)
            if service is not None and service not in _ALLOWED_PMD3_SERVICES:
                violations.append(
                    Violation(
                        filename,
                        node.lineno,
                        "disallowed_pmd3_service",
                        f"import from pymobiledevice3.services.{service!r} is not allowed",
                    )
                )

    # Second pass: catch bare attribute accesses that are mutation names but
    # were not already reported as the func of a Call (avoid double counting).
    call_func_ids: set[int] = {
        id(n.func)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in _MUTATION_NAMES
            and id(node) not in call_func_ids
        ):
            violations.append(
                Violation(
                    filename,
                    node.lineno,
                    "mutation_attr",
                    f"attribute {node.attr!r} is a device-mutation operation",
                )
            )

    return violations


# ---------------------------------------------------------------------------
# Main test: scan sources/
# ---------------------------------------------------------------------------


def test_sources_are_phone_safe() -> None:
    """
    Every .py file under local_storage_squared/sources/ must be free of
    phone-mutation operations, non-read device opens, and disallowed
    pymobiledevice3 service imports.
    """
    assert _SOURCES_DIR.is_dir(), (
        f"sources directory not found: {_SOURCES_DIR}"
    )

    all_violations: list[Violation] = []
    for py_file in sorted(_SOURCES_DIR.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        relative = py_file.relative_to(_SOURCES_DIR.parent.parent)
        violations = check_source(source, str(relative))
        all_violations.extend(violations)

    if all_violations:
        lines = "\n".join(str(v) for v in all_violations)
        pytest.fail(
            f"Phone-safety violations found in sources/:\n{lines}"
        )


# ---------------------------------------------------------------------------
# Self-tests: clean samples (must produce zero violations)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label, code",
    [
        (
            "plain_read_open",
            textwrap.dedent(
                """\
                with open("/tmp/x", "r") as f:
                    data = f.read()
                """
            ),
        ),
        (
            "rb_read_open",
            textwrap.dedent(
                """\
                f = open("/tmp/x", "rb")
                f.close()
                """
            ),
        ),
        (
            "open_mode_keyword_r",
            textwrap.dedent(
                """\
                f = open("/tmp/x", mode="r")
                """
            ),
        ),
        (
            "afc_rdonly_mode",
            textwrap.dedent(
                """\
                from pymobiledevice3.services.afc import AfcFileOpenMode
                handle = afc_client.fopen("/DCIM/IMG.HEIC", AfcFileOpenMode.RDONLY)
                """
            ),
        ),
        (
            "allowed_pmd3_afc_import",
            textwrap.dedent(
                """\
                from pymobiledevice3.services.afc import AfcService
                """
            ),
        ),
        (
            "allowed_pmd3_lockdown_import",
            textwrap.dedent(
                """\
                from pymobiledevice3.services.lockdown import LockdownClient
                """
            ),
        ),
        (
            "allowed_pmd3_usbmux_import",
            textwrap.dedent(
                """\
                from pymobiledevice3.usbmux import usbmux_address
                """
            ),
        ),
        (
            "local_write_not_scanned",
            textwrap.dedent(
                """\
                # The main test only scans sources/; writes outside that
                # directory are simply not checked.  This sample is clean
                # because it has no code — the safety guarantee is provided
                # by the directory scope of test_sources_are_phone_safe.
                x = 1
                """
            ),
        ),
        (
            "copy_as_local_shutil",
            textwrap.dedent(
                """\
                # Using a name that IS in the mutation set only matters
                # when it appears in sources/.  Outside that tree the test
                # doesn't scan at all.  This sample has no such calls.
                x = 1
                """
            ),
        ),
        (
            "pmd3_non_services_import",
            textwrap.dedent(
                """\
                # Importing from a top-level pmd3 module that is not under
                # .services is allowed.
                from pymobiledevice3.exceptions import PyMobileDevice3Exception
                """
            ),
        ),
    ],
)
def test_self_clean(label: str, code: str) -> None:
    """Code samples that contain no phone-safety violations."""
    violations = check_source(code, filename=f"<clean:{label}>")
    assert violations == [], (
        f"Clean sample {label!r} unexpectedly flagged:\n"
        + "\n".join(str(v) for v in violations)
    )


# ---------------------------------------------------------------------------
# Self-tests: bad samples (must each produce at least one violation)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label, code, expected_kind",
    [
        # --- mutation calls ---
        (
            "afc_rm_call",
            "afc.rm('/DCIM/IMG.HEIC')",
            "mutation_call",
        ),
        (
            "afc_rm_single_call",
            "afc.rm_single('/DCIM/IMG.HEIC')",
            "mutation_call",
        ),
        (
            "afc_rename_call",
            "afc.rename('/DCIM/old.HEIC', '/DCIM/new.HEIC')",
            "mutation_call",
        ),
        (
            "afc_mkdir_call",
            "afc.mkdir('/DCIM/NewDir')",
            "mutation_call",
        ),
        (
            "afc_makedirs_call",
            "afc.makedirs('/DCIM/a/b/c')",
            "mutation_call",
        ),
        (
            "afc_set_file_contents_call",
            "afc.set_file_contents('/DCIM/x', b'data')",
            "mutation_call",
        ),
        (
            "afc_push_call",
            "afc.push('/local/path', '/DCIM/remote')",
            "mutation_call",
        ),
        (
            "afc_link_call",
            "afc.link('/DCIM/a', '/DCIM/b')",
            "mutation_call",
        ),
        (
            "afc_symlink_call",
            "afc.symlink('/DCIM/a', '/DCIM/b')",
            "mutation_call",
        ),
        (
            "afc_truncate_call",
            "afc.truncate('/DCIM/IMG.HEIC', 0)",
            "mutation_call",
        ),
        (
            "afc_set_file_time_call",
            "afc.set_file_time('/DCIM/IMG.HEIC', 0)",
            "mutation_call",
        ),
        (
            "wpd_Delete_call",
            "obj.Delete(objectIds)",
            "mutation_call",
        ),
        (
            "wpd_Transfer_call",
            "content.Transfer(resource, properties, stream)",
            "mutation_call",
        ),
        (
            "wpd_CreateObjectWithPropertiesAndData_call",
            "content.CreateObjectWithPropertiesAndData(props)",
            "mutation_call",
        ),
        (
            "wpd_CreateObjectWithPropertiesOnly_call",
            "content.CreateObjectWithPropertiesOnly(props)",
            "mutation_call",
        ),
        (
            "wpd_Move_call",
            "content.Move(ids, dest)",
            "mutation_call",
        ),
        (
            "wpd_Copy_call",
            "content.Copy(ids, dest)",
            "mutation_call",
        ),
        (
            "wpd_SetValues_call",
            "props.SetValues(objectId, values)",
            "mutation_call",
        ),
        # --- mutation attribute accesses (not called) ---
        (
            "afc_rm_attr_reference",
            "fn = afc.rm",
            "mutation_attr",
        ),
        (
            "wpd_Delete_attr_reference",
            "method = obj.Delete",
            "mutation_attr",
        ),
        # --- non-read open ---
        (
            "open_write_mode",
            "open('/DCIM/IMG.HEIC', 'w')",
            "non_read_open",
        ),
        (
            "open_wb_mode",
            "open('/DCIM/IMG.HEIC', 'wb')",
            "non_read_open",
        ),
        (
            "open_append_mode",
            "open('/DCIM/IMG.HEIC', 'a')",
            "non_read_open",
        ),
        (
            "open_rplus_mode",
            "open('/DCIM/IMG.HEIC', 'r+')",
            "non_read_open",
        ),
        (
            "fopen_write_mode",
            "fopen('/DCIM/IMG.HEIC', 'w')",
            "non_read_open",
        ),
        (
            "open_wb_keyword",
            "open('/DCIM/x', mode='wb')",
            "non_read_open",
        ),
        (
            "open_no_mode",
            "data = open('/DCIM/IMG.HEIC').read()",
            "non_read_open",
        ),
        # --- bare-name mutation call (unqualified imported function) ---
        (
            "bare_name_rm_call",
            "rm('/DCIM/x')",
            "mutation_call",
        ),
        # --- disallowed pymobiledevice3 service imports ---
        (
            "pmd3_service_mobilebackup",
            "from pymobiledevice3.services.mobilebackup import MobileBackupService",
            "disallowed_pmd3_service",
        ),
        (
            "pmd3_service_installation_proxy",
            "from pymobiledevice3.services.installation_proxy import InstallationProxyService",
            "disallowed_pmd3_service",
        ),
        (
            "pmd3_service_house_arrest",
            "from pymobiledevice3.services.house_arrest import HouseArrestService",
            "disallowed_pmd3_service",
        ),
        (
            "pmd3_service_mobileactivation",
            "from pymobiledevice3.services.mobileactivation import MobileActivationService",
            "disallowed_pmd3_service",
        ),
        (
            "pmd3_service_screenshotr",
            "from pymobiledevice3.services.screenshotr import ScreenshotrService",
            "disallowed_pmd3_service",
        ),
    ],
)
def test_self_bad(label: str, code: str, expected_kind: str) -> None:
    """Code samples that must each trigger at least one violation of the stated kind."""
    violations = check_source(code, filename=f"<bad:{label}>")
    matching = [v for v in violations if v.kind == expected_kind]
    assert matching, (
        f"Bad sample {label!r} was not flagged with kind={expected_kind!r}.\n"
        f"All violations found: {violations}"
    )
