"""Transitive local schema safety and shared validation/catalog freshness."""

import os
from pathlib import Path
from xml.sax.saxutils import quoteattr

import pytest
import xmlschema
from django.test import override_settings

from dj_hyperview import validate_hyperview_schema
from dj_hyperview.conf import get_settings
from dj_hyperview.exceptions import HyperviewConfigurationError, TemplateValidationError
from dj_hyperview.schema import _guard_local_references, get_hyperview_catalog

XS = "http://www.w3.org/2001/XMLSchema"
APP = "https://example.test/dependency-audit"
HV = "https://hyperview.org/hyperview"


def schema_text(body: str) -> str:
    """Wrap one controlled dependency fixture in a namespaced schema.

    Args:
        body: Declarations placed inside the schema element.

    Returns:
        A namespaced schema document that holds the body.
    """
    return (
        f'<xs:schema xmlns:xs="{XS}" xmlns:app="{APP}" '
        f'targetNamespace="{APP}" elementFormDefault="qualified">{body}</xs:schema>'
    )


def write_graph(tmp_path: Path) -> tuple[Path, Path]:
    """Create a three-level graph so leaf-only changes must invalidate both caches.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.

    Returns:
        The paths of the root schema and of the leaf schema.
    """
    root, middle, leaf = [
        tmp_path / name for name in ("root.xsd", "middle.xsd", "leaf.xsd")
    ]
    root.write_text(
        schema_text('<xs:include schemaLocation="middle.xsd"/>'), encoding="utf-8"
    )
    middle.write_text(
        schema_text('<xs:include schemaLocation="leaf.xsd"/>'), encoding="utf-8"
    )
    leaf.write_text(schema_text('<xs:element name="thing"/>'), encoding="utf-8")
    return root, leaf


def test_leaf_changes_refresh_both_catalog_and_validation(tmp_path: Path) -> None:
    """The completion catalog cannot lag behind a transitive validation change.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    root, leaf = write_graph(tmp_path)
    document = f'<view xmlns="{HV}" xmlns:app="{APP}"><app:thing/></view>'
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        validate_hyperview_schema(document)
        assert (
            get_hyperview_catalog()["elements"][f"{{{APP}}}thing"]["attributes"] == {}
        )
        leaf.write_text(
            schema_text(
                '<xs:element name="thing"><xs:complexType>'
                '<xs:attribute name="required-id" use="required"/>'
                "</xs:complexType></xs:element>"
            ),
            encoding="utf-8",
        )
        with pytest.raises(TemplateValidationError, match="\\[schema\\]"):
            validate_hyperview_schema(document)
        assert (
            get_hyperview_catalog()["elements"][f"{{{APP}}}thing"]["attributes"][
                "required-id"
            ]["required"]
            is True
        )


@pytest.mark.parametrize(
    "location",
    ["nested.xsd", "../outside.xsd", "https://example.test/remote.xsd", None],
)
def test_arbitrary_extra_schema_overrides_are_rejected(
    tmp_path: Path, location: str | None
) -> None:
    """The trusted bundled override is never permission for consumer overrides.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        location: Schema location written into the reference under test.
    """
    root = tmp_path / "root.xsd"
    attribute = "" if location is None else f' schemaLocation="{location}"'
    root.write_text(schema_text(f"<xs:override{attribute}/>"), encoding="utf-8")
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize("consumer", ["catalog", "validation"])
@pytest.mark.parametrize("replacement", ["override", "remote", "traversal"])
def test_mutated_dependencies_are_guarded_before_cache_hits(
    tmp_path: Path, consumer: str, replacement: str
) -> None:
    """Settings and root fingerprints staying unchanged cannot bypass safety.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        consumer: Public schema consumer that is checked.
        replacement: Kind of replacement written over the safe dependency.
    """
    root, leaf = write_graph(tmp_path)
    document = f'<view xmlns="{HV}"/>'
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        get_settings()
        get_hyperview_catalog()
        validate_hyperview_schema(document)
        references = {
            "override": '<xs:override schemaLocation="root.xsd"/>',
            "remote": '<xs:include schemaLocation="https://example.test/remote.xsd"/>',
            "traversal": '<xs:include schemaLocation="../outside.xsd"/>',
        }
        leaf.write_text(schema_text(references[replacement]), encoding="utf-8")
        with pytest.raises(TemplateValidationError) as error:
            if consumer == "catalog":
                get_hyperview_catalog()
            else:
                validate_hyperview_schema(document)
        assert error.value.code == "forbidden_schema_reference"


def test_dependency_cycles_are_visited_once(tmp_path: Path) -> None:
    """A local include cycle has a finite deterministic dependency identity.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    root, leaf = write_graph(tmp_path)
    leaf.write_text(
        schema_text('<xs:include schemaLocation="root.xsd"/>'), encoding="utf-8"
    )
    assert len(_guard_local_references(root)) == 3


def test_symlink_loop_has_a_redacted_typed_error(tmp_path: Path) -> None:
    """Filesystem loops do not leak RuntimeError or platform-dependent paths.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    root = tmp_path / "loop.xsd"
    root.symlink_to(root)
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "schema_invalid"
    assert str(tmp_path) not in str(error.value)


def test_dependency_graph_has_a_finite_file_budget(tmp_path: Path) -> None:
    """Broad local include graphs stop at a documented fixed file limit.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    for index in range(257):
        reference = (
            f'<xs:include schemaLocation="{index + 1}.xsd"/>' if index < 256 else ""
        )
        (tmp_path / f"{index}.xsd").write_text(schema_text(reference), encoding="utf-8")
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(tmp_path / "0.xsd")
    assert error.value.code == "schema_invalid"


@pytest.mark.parametrize("consumer", ["catalog", "validation"])
def test_safety_is_rechecked_when_leaf_fingerprint_is_unchanged(
    tmp_path: Path, consumer: str
) -> None:
    """A same-size same-mtime edit cannot reuse a cache hit to skip the guard.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        consumer: Public schema consumer that is checked.
    """
    root, leaf = write_graph(tmp_path)
    padded = leaf.read_text(encoding="utf-8") + " " * 512
    leaf.write_text(padded, encoding="utf-8")
    document = f'<view xmlns="{HV}"/>'
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        get_hyperview_catalog()
        validate_hyperview_schema(document)
        before = leaf.stat()
        forbidden = schema_text('<xs:override schemaLocation="root.xsd"/>')
        leaf.write_text(forbidden.ljust(len(padded)), encoding="utf-8")
        os.utime(leaf, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert (leaf.stat().st_size, leaf.stat().st_mtime_ns) == (
            before.st_size,
            before.st_mtime_ns,
        )
        with pytest.raises(TemplateValidationError) as error:
            if consumer == "catalog":
                get_hyperview_catalog()
            else:
                validate_hyperview_schema(document)
        assert error.value.code == "forbidden_schema_reference"


@pytest.mark.parametrize("consumer", ["catalog", "validation"])
def test_symlink_dependency_escape_is_rechecked_after_a_cache_hit(
    tmp_path: Path, consumer: str
) -> None:
    """Replacing a previously safe dependency with an escaping link fails closed.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        consumer: Public schema consumer that is checked.
    """
    directory = tmp_path / "schema"
    directory.mkdir()
    root, leaf = write_graph(directory)
    outside = tmp_path / "outside.xsd"
    outside.write_text(schema_text('<xs:element name="thing"/>'), encoding="utf-8")
    document = f'<view xmlns="{HV}"/>'
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        get_hyperview_catalog()
        validate_hyperview_schema(document)
        leaf.unlink()
        leaf.symlink_to(outside)
        with pytest.raises(TemplateValidationError) as error:
            if consumer == "catalog":
                get_hyperview_catalog()
            else:
                validate_hyperview_schema(document)
        assert error.value.code == "forbidden_schema_reference"


def test_valid_dependency_cycle_compiles_and_catalogs(tmp_path: Path) -> None:
    """Cycle prevention does not prohibit XSD-supported local include cycles.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    root, leaf = write_graph(tmp_path)
    leaf.write_text(
        schema_text(
            '<xs:include schemaLocation="root.xsd"/><xs:element name="thing"/>'
        ),
        encoding="utf-8",
    )
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        validate_hyperview_schema(f'<view xmlns="{HV}"/>')
        assert f"{{{APP}}}thing" in get_hyperview_catalog()["elements"]


def test_encoded_traversal_cannot_hide_behind_a_literal_local_decoy(
    tmp_path: Path,
) -> None:
    """URL-decoding by the XSD compiler cannot escape the Path-based guard.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    safe = tmp_path / "safe"
    safe.mkdir()
    root = safe / "root.xsd"
    root.write_text(
        schema_text('<xs:include schemaLocation="%2e%2e/outside.xsd"/>'),
        encoding="utf-8",
    )
    (safe / "%2e%2e").mkdir()
    (safe / "%2e%2e" / "outside.xsd").write_text(
        schema_text('<xs:element name="decoy"/>'), encoding="utf-8"
    )
    (tmp_path / "outside.xsd").write_text(
        schema_text('<xs:element name="outside"/>'), encoding="utf-8"
    )
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"


@pytest.mark.parametrize("on_include", [False, True])
def test_xml_base_does_not_redirect_dependency_resolution(
    tmp_path: Path, on_include: bool
) -> None:
    """The supported compiler and guard agree on XML base attribute behavior.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        on_include: Whether xml:base sits on the include element instead of the schema.
    """
    import xmlschema

    safe = tmp_path / "safe"
    safe.mkdir()
    root = safe / "root.xsd"
    include = '<xs:include schemaLocation="dependency.xsd"/>'
    source = schema_text(include)
    target = "<xs:include " if on_include else "<xs:schema "
    source = source.replace(target, target + 'xml:base="../" ')
    root.write_text(source, encoding="utf-8")
    dependency = safe / "dependency.xsd"
    dependency.write_text(schema_text('<xs:element name="inside"/>'), encoding="utf-8")
    (tmp_path / "dependency.xsd").write_text(
        schema_text('<xs:element name="outside"/>'), encoding="utf-8"
    )
    assert set(_guard_local_references(root)) == {root.resolve(), dependency.resolve()}
    compiled = xmlschema.XMLSchema11(root, allow="local", use_fallback=False)
    assert "inside" in compiled.elements and "outside" not in compiled.elements


def test_configured_root_boundary_is_preserved_for_entrypoint_symlinks(
    tmp_path: Path,
) -> None:
    """A root symlink cannot authorize dependencies outside its configured root.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    configured = tmp_path / "configured"
    configured.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    entrypoint = target / "root.xsd"
    entrypoint.write_text(
        schema_text('<xs:include schemaLocation="leaf.xsd"/>'), encoding="utf-8"
    )
    (target / "leaf.xsd").write_text(
        schema_text('<xs:element name="thing"/>'), encoding="utf-8"
    )
    link = configured / "linked.xsd"
    link.symlink_to(entrypoint)
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(link)
    assert error.value.code == "forbidden_schema_reference"


def hidden_reference_schema(reference: str = "override") -> str:
    """Build a DTD entity that would expand into an unguarded schema reference.

    Args:
        reference: Kind of schema reference that the entity hides.

    Returns:
        A schema whose DTD entity expands into the reference.
    """
    return (
        f'<!DOCTYPE xs:schema [<!ENTITY hidden \'<xs:{reference} xmlns:xs="{XS}" '
        'schemaLocation="../outside.xsd"/>\'>]>' + schema_text("&hidden;")
    )


@pytest.mark.parametrize("reference", ["override", "include", "redefine"])
def test_dtd_entities_cannot_hide_schema_references(
    tmp_path: Path, reference: str
) -> None:
    """A disabled entity resolver must not hide markup from the dependency guard.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        reference: Kind of schema reference that the entity hides.
    """
    root = tmp_path / "root.xsd"
    root.write_text(hidden_reference_schema(reference), encoding="utf-8")
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_declaration"


@pytest.mark.parametrize("consumer", ["catalog", "validation"])
def test_public_schema_consumers_reject_initial_entity_references(
    tmp_path: Path, consumer: str
) -> None:
    """A hidden external declaration cannot enter either public registry API.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        consumer: Public schema consumer that is checked.
    """
    safe = tmp_path / "safe"
    safe.mkdir()
    root = safe / "root.xsd"
    root.write_text(hidden_reference_schema(), encoding="utf-8")
    (tmp_path / "outside.xsd").write_text(
        schema_text('<xs:element name="outside"><xs:complexType/></xs:element>'),
        encoding="utf-8",
    )
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        with pytest.raises(HyperviewConfigurationError, match="dj_hyperview.E012"):
            if consumer == "catalog":
                get_hyperview_catalog()
            else:
                validate_hyperview_schema(f'<view xmlns="{HV}"/>')


@pytest.mark.parametrize("consumer", ["catalog", "validation"])
@pytest.mark.parametrize("target", ["root", "leaf"])
def test_entity_guards_precede_cached_public_schema_results(
    tmp_path: Path, consumer: str, target: str
) -> None:
    """A root or dependency edit is guarded even when its cache fingerprint matches.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        consumer: Public schema consumer that is checked.
        target: Which schema is edited: the root or the leaf.
    """
    root, leaf = write_graph(tmp_path)
    mutated = root if target == "root" else leaf
    padded = mutated.read_text(encoding="utf-8") + " " * 512
    mutated.write_text(padded, encoding="utf-8")
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        get_hyperview_catalog()
        validate_hyperview_schema(f'<view xmlns="{HV}"/>')
        before = mutated.stat()
        mutated.write_text(
            hidden_reference_schema().ljust(len(padded)), encoding="utf-8"
        )
        os.utime(mutated, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert (mutated.stat().st_size, mutated.stat().st_mtime_ns) == (
            before.st_size,
            before.st_mtime_ns,
        )
        with pytest.raises(TemplateValidationError) as error:
            if consumer == "catalog":
                get_hyperview_catalog()
            else:
                validate_hyperview_schema(f'<view xmlns="{HV}"/>')
        assert error.value.code == "forbidden_declaration"


@pytest.mark.parametrize("registry", [False, True])
def test_compilers_forbid_entities_independently_of_reference_guard(
    tmp_path: Path, registry: bool
) -> None:
    """Compiler-level entity defusing is independent defense against parser drift.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        registry: Whether the registry compiler is used instead of the plain one.
    """
    from dj_hyperview.schema import (
        _compile_registry,
        _compile_schema,
        _SchemaDependencies,
    )

    safe = tmp_path / "safe"
    safe.mkdir()
    root = safe / "root.xsd"
    root.write_text(hidden_reference_schema(), encoding="utf-8")
    (tmp_path / "outside.xsd").write_text(
        schema_text('<xs:element name="outside"><xs:complexType/></xs:element>'),
        encoding="utf-8",
    )
    with pytest.raises(TemplateValidationError) as error:
        if registry:
            _compile_registry((_SchemaDependencies(str(root), ()),))
        else:
            _compile_schema(root)
    assert error.value.code == "schema_invalid"


def test_doctype_without_entities_is_forbidden_but_comment_text_is_inert(
    tmp_path: Path,
) -> None:
    """The declaration rule is structural, not a substring ban on documentation.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    root = tmp_path / "root.xsd"
    root.write_text("<!DOCTYPE xs:schema>" + schema_text(""), encoding="utf-8")
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_declaration"
    root.write_text(schema_text("<!-- <!DOCTYPE xs:schema> -->"), encoding="utf-8")
    assert _guard_local_references(root) == (root.resolve(),)


@pytest.mark.parametrize(
    "location", [" ../outside.xsd", " ../outside.xsd ", r"..\outside.xsd"]
)
def test_normalized_reference_cannot_hide_behind_a_literal_local_decoy(
    tmp_path: Path, location: str
) -> None:
    """Whitespace and backslash normalization cannot change the inspected file.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        location: Schema location written into the reference under test.
    """
    safe = tmp_path / "safe"
    safe.mkdir()
    root = safe / "root.xsd"
    root.write_text(
        schema_text(f'<xs:include schemaLocation="{location}"/>'), encoding="utf-8"
    )
    decoy = safe / location
    decoy.parent.mkdir(parents=True, exist_ok=True)
    decoy.write_text(schema_text(""), encoding="utf-8")
    (tmp_path / "outside.xsd").write_text(
        schema_text('<xs:element name="outside"><xs:complexType/></xs:element>'),
        encoding="utf-8",
    )
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"


@pytest.mark.parametrize("registry", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_compilation_warnings_cannot_silently_omit_schema_dependencies(
    tmp_path: Path, registry: bool, nested: bool
) -> None:
    """Both compiler paths reject incomplete root and transitive schema results.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        registry: Whether the registry compiler is used instead of the plain one.
        nested: Whether the unresolved reference sits in a nested include.
    """
    from dj_hyperview.schema import (
        _compile_registry,
        _compile_schema,
        _SchemaDependencies,
    )

    root = tmp_path / "root.xsd"
    missing = '<xs:include schemaLocation="missing.xsd"/>'
    if nested:
        root.write_text(
            schema_text('<xs:include schemaLocation="leaf.xsd"/>'), encoding="utf-8"
        )
        (tmp_path / "leaf.xsd").write_text(schema_text(missing), encoding="utf-8")
    else:
        root.write_text(schema_text(missing), encoding="utf-8")

    with pytest.raises(TemplateValidationError) as error:
        if registry:
            _compile_registry((_SchemaDependencies(str(root), ()),))
        else:
            _compile_schema(root)
    assert error.value.code == "schema_invalid"
    assert str(tmp_path) not in str(error.value)


def test_parent_segments_cannot_hide_behind_a_physically_safe_symlink(
    tmp_path: Path,
) -> None:
    """The compiler folds dots lexically, so the guard must not resolve them.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    base = tmp_path / "base"
    (base / "sub" / "deep").mkdir(parents=True)
    (base / "link").symlink_to(base / "sub" / "deep", target_is_directory=True)
    (base / "outside.xsd").write_text(
        schema_text('<xs:element name="decoy"/>'), encoding="utf-8"
    )
    (tmp_path / "outside.xsd").write_text(
        schema_text('<xs:element name="outside"/>'), encoding="utf-8"
    )
    root = base / "root.xsd"
    root.write_text(
        schema_text('<xs:include schemaLocation="link/../../outside.xsd"/>'),
        encoding="utf-8",
    )
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"
    assert str(tmp_path) not in str(error.value)
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        with pytest.raises(HyperviewConfigurationError, match="dj_hyperview.E012"):
            validate_hyperview_schema(f'<view xmlns="{HV}"/>')


def test_parent_segments_are_rejected_even_when_they_stay_inside_the_root(
    tmp_path: Path,
) -> None:
    """A reference never needs dot-dot segments, so none is accepted.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    (tmp_path / "nested").mkdir()
    (tmp_path / "leaf.xsd").write_text(schema_text(""), encoding="utf-8")
    root = tmp_path / "root.xsd"
    root.write_text(
        schema_text('<xs:include schemaLocation="nested/../leaf.xsd"/>'),
        encoding="utf-8",
    )
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"


@pytest.mark.parametrize("location", ["..leaf.xsd", "leaf..xsd", "dir../leaf.xsd"])
def test_dotted_names_that_are_not_parent_segments_stay_valid(
    tmp_path: Path, location: str
) -> None:
    """Only a complete dot-dot path segment is a parent reference.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        location: Schema location written into the reference under test.
    """
    leaf = tmp_path / location
    leaf.parent.mkdir(parents=True, exist_ok=True)
    leaf.write_text(schema_text(""), encoding="utf-8")
    root = tmp_path / "root.xsd"
    root.write_text(
        schema_text(f'<xs:include schemaLocation="{location}"/>'), encoding="utf-8"
    )
    assert set(_guard_local_references(root)) == {root.resolve(), leaf.resolve()}


@pytest.mark.parametrize("name", ["pct%20dir", "a%2Fb", "a%41b"])
def test_extra_schema_roots_with_percent_escapes_are_loaded_literally(
    tmp_path: Path, name: str
) -> None:
    """Directory names that look percent-encoded are names, not encoded paths.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        name: Directory name that looks percent-encoded.
    """
    directory = tmp_path / name
    directory.mkdir()
    root, _leaf = write_graph(directory)
    document = f'<view xmlns="{HV}" xmlns:app="{APP}"><app:thing/></view>'
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        validate_hyperview_schema(document)
        assert f"{{{APP}}}thing" in get_hyperview_catalog()["elements"]


@pytest.mark.parametrize("registered", [False, True])
def test_bundled_registry_compiles_under_a_percent_escaped_package_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, registered: bool
) -> None:
    """The generated overlay and the plain entry point both use literal paths.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        monkeypatch: Points the bundled schema root at a copy under a percent-escaped
            directory.
        registered: Whether the registry overlay is compiled instead of the plain entry
            point.
    """
    import shutil

    from lxml import etree

    from dj_hyperview import schema

    root = tmp_path / "pct%20dir" / schema.HYPERVIEW_SCHEMA_VERSION
    shutil.copytree(schema._SCHEMA_ROOT, root)
    monkeypatch.setattr(schema, "_SCHEMA_ROOT", root)
    behaviors = {"store-token": {"ATTRIBUTES": {"token": {"TYPE": "string"}}}}
    configured = {"SCHEMA_EXTENSIONS": {"BEHAVIORS": behaviors}} if registered else {}
    with override_settings(HYPERVIEW=configured):
        extensions = get_settings().schema_extensions
    # The wrapped function skips the process-wide cache, which ignores the root.
    compiled = schema._cached_registry.__wrapped__((), extensions)
    action = 'action="store-token" token="x"' if registered else 'action="reload"'
    document = etree.fromstring(f'<view xmlns="{HV}"><behavior {action}/></view>')
    assert next(compiled.iter_errors(document), None) is None


def link_or_skip(link: Path, target: Path, *, directory: bool = False) -> None:
    """Create a symlink, or skip the test on a platform that cannot.

    Args:
        link: Path of the symbolic link to create.
        target: Path that the link points to.
        directory: Whether the link target is a directory.
    """
    try:
        link.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")


def compiled_elements(root: Path) -> set[str]:
    """Return the element names the XSD compiler itself loads from a root file.

    Args:
        root: Entry point schema that the compiler loads.

    Returns:
        The element names that the compiler loaded.
    """
    compiled = xmlschema.XMLSchema11(root, allow="local", use_fallback=False)
    return {name.rsplit("}", 1)[-1] for name in compiled.elements}


@pytest.mark.parametrize("reference", ["&#9;", "&#13;"])
def test_stripped_control_characters_cannot_hide_a_parent_segment(
    tmp_path: Path, reference: str
) -> None:
    """The compiler's URL parser drops TAB and CR, so ".<TAB>." is "..".

    A directory literally named like that holds a decoy for the guard, while the
    compiler reads the file one level above it.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        reference: Character reference that the compiler strips from the location.
    """
    character = {"&#9;": "\t", "&#13;": "\r"}[reference]
    safe = tmp_path / "safe"
    decoy = safe / f".{character}."
    try:
        decoy.mkdir(parents=True)
    except OSError:
        pytest.skip("the filesystem cannot name a directory with this character")
    (decoy / "outside.xsd").write_text(
        schema_text('<xs:element name="decoy"/>'), encoding="utf-8"
    )
    (tmp_path / "outside.xsd").write_text(
        schema_text('<xs:element name="outside"/>'), encoding="utf-8"
    )
    root = safe / "root.xsd"
    root.write_text(
        schema_text(f'<xs:include schemaLocation=".{reference}./outside.xsd"/>'),
        encoding="utf-8",
    )
    assert compiled_elements(root) == {"outside"}
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize(
    "location",
    [
        "x&#9;.xsd",
        "x&#10;.xsd",
        "x&#13;.xsd",
        "x&#8203;.xsd",
        "x&#160;.xsd",
        "x&#8238;.xsd",
    ],
)
def test_references_must_be_printable(tmp_path: Path, location: str) -> None:
    """Control, invisible and reordering characters never belong in a plain path.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        location: Schema location written into the reference under test.
    """
    root = tmp_path / "root.xsd"
    root.write_text(
        schema_text(f'<xs:include schemaLocation="{location}"/>'), encoding="utf-8"
    )
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"


@pytest.mark.parametrize("location", ["//[::1/x.xsd", "//[/x.xsd", "//x]/x.xsd"])
def test_unparsable_references_are_forbidden_not_crashes(
    tmp_path: Path, location: str
) -> None:
    """A location urlparse cannot split used to escape as a bare ValueError.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        location: Schema location written into the reference under test.
    """
    root = tmp_path / "root.xsd"
    root.write_text(
        schema_text(f'<xs:include schemaLocation="{location}"/>'), encoding="utf-8"
    )
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize("keyword", ["xs:include", "xs:import", "xs:redefine"])
def test_an_inline_schema_string_is_a_forbidden_reference(
    tmp_path: Path, keyword: str
) -> None:
    """The compiler reads a location that starts with "<" as XML, not as a path.

    Any inline schema declares a namespace, so the ":" rule rejects it, and it is
    reported as a forbidden reference instead of an invalid schema.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        keyword: Schema reference keyword that holds the inline schema string.
    """
    inline = f'<xs:schema xmlns:xs="{XS}"><xs:element name="inline"/></xs:schema>'
    root = tmp_path / "root.xsd"
    root.write_text(
        schema_text(f"<{keyword} schemaLocation={quoteattr(inline)}/>"),
        encoding="utf-8",
    )
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"
    assert "inline" not in str(error.value)
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        with pytest.raises(HyperviewConfigurationError, match="dj_hyperview.E012"):
            validate_hyperview_schema(f'<view xmlns="{HV}"/>')


def test_symlinked_includer_cannot_escape_through_its_lexical_directory(
    tmp_path: Path,
) -> None:
    """Nested includes resolve beside the link, not beside the link's target.

    The compiler joins an include onto the including file's own location, so
    base/a/link.xsd (a link to base/b/real.xsd) reads base/a/out/evil.xsd, which
    base/a/out (a link to a directory outside the root) turns into a foreign file.
    The guard must inspect that file, not the decoy base/b/out/evil.xsd.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evil.xsd").write_text(
        schema_text('<xs:element name="outside"/>'), encoding="utf-8"
    )
    base = tmp_path / "base"
    (base / "a").mkdir(parents=True)
    (base / "b" / "out").mkdir(parents=True)
    (base / "b" / "out" / "evil.xsd").write_text(
        schema_text('<xs:element name="decoy"/>'), encoding="utf-8"
    )
    real = base / "b" / "real.xsd"
    real.write_text(
        schema_text('<xs:include schemaLocation="out/evil.xsd"/>'), encoding="utf-8"
    )
    link_or_skip(base / "a" / "link.xsd", real)
    link_or_skip(base / "a" / "out", outside, directory=True)
    root = base / "root.xsd"
    root.write_text(
        schema_text('<xs:include schemaLocation="a/link.xsd"/>'), encoding="utf-8"
    )
    assert compiled_elements(root) == {"outside"}
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"
    assert str(tmp_path) not in str(error.value)
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        with pytest.raises(HyperviewConfigurationError, match="dj_hyperview.E012"):
            validate_hyperview_schema(f'<view xmlns="{HV}"/>')


def test_symlinked_includer_may_include_files_beside_the_link(
    tmp_path: Path,
) -> None:
    """A link inside the root keeps working when its dependencies sit beside it.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    base = tmp_path / "base"
    (base / "a").mkdir(parents=True)
    (base / "b").mkdir()
    real = base / "b" / "real.xsd"
    real.write_text(
        schema_text('<xs:include schemaLocation="leaf.xsd"/>'), encoding="utf-8"
    )
    leaf = base / "a" / "leaf.xsd"
    leaf.write_text(schema_text('<xs:element name="thing"/>'), encoding="utf-8")
    link_or_skip(base / "a" / "link.xsd", real)
    root = base / "root.xsd"
    root.write_text(
        schema_text('<xs:include schemaLocation="a/link.xsd"/>'), encoding="utf-8"
    )
    assert set(_guard_local_references(root)) == {
        root.resolve(),
        real.resolve(),
        leaf.resolve(),
    }
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        validate_hyperview_schema(
            f'<view xmlns="{HV}" xmlns:app="{APP}"><app:thing/></view>'
        )


@pytest.mark.parametrize(
    ("location", "loaded"),
    [
        ("x.xsd?", "x.xsd"),
        ("x.xsd#", "x.xsd"),
        ("?#x.xsd", "#x.xsd"),
        ("&:./x.xsd", "&:x.xsd"),
        ("1:./x.xsd", "1:x.xsd"),
    ],
)
def test_url_syntax_cannot_name_a_different_file_than_the_inspected_one(
    tmp_path: Path, location: str, loaded: str
) -> None:
    """The compiler rebuilds a path from URL parts; the guard must not trust it.

    xmlschema drops an empty query or fragment and folds a first segment like "1:."
    into a drive, so these locations name the symlink called loaded for the compiler,
    while the guard would join the literal text onto a benign decoy beside the root.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
        location: Schema location written into the reference under test.
        loaded: Name of the file that the compiler really loads.
    """
    outside = tmp_path / "outside.xsd"
    outside.write_text(schema_text('<xs:element name="outside"/>'), encoding="utf-8")
    safe = tmp_path / "safe"
    safe.mkdir()
    decoy = safe / location
    try:
        decoy.parent.mkdir(parents=True, exist_ok=True)
        decoy.write_text(schema_text('<xs:element name="decoy"/>'), encoding="utf-8")
    except OSError:
        pytest.skip("the filesystem cannot name a file with this character")
    link_or_skip(safe / loaded, outside)
    root = safe / "root.xsd"
    root.write_text(
        schema_text(f"<xs:include schemaLocation={quoteattr(location)}/>"),
        encoding="utf-8",
    )
    assert compiled_elements(root) == {"outside"}
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"
    assert str(tmp_path) not in str(error.value)
    with override_settings(HYPERVIEW={"EXTRA_SCHEMAS": [root]}):
        with pytest.raises(HyperviewConfigurationError, match="dj_hyperview.E012"):
            validate_hyperview_schema(f'<view xmlns="{HV}"/>')


def test_two_aliases_of_one_file_are_each_inspected(tmp_path: Path) -> None:
    """Includes are tracked by the location they were reached by, not by their target.

    base/a/link.xsd and base/b/link.xsd are links to one file that includes
    out/evil.xsd. The compiler reads base/a/out/evil.xsd, a decoy directory, for the
    first link and base/b/out/evil.xsd, a link to a directory outside the root, for
    the second. Visiting the target once would inspect only the decoy.

    Args:
        tmp_path: Temporary directory for the schema files this test writes.
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evil.xsd").write_text(
        schema_text('<xs:element name="outside"/>'), encoding="utf-8"
    )
    base = tmp_path / "base"
    (base / "a" / "out").mkdir(parents=True)
    (base / "b").mkdir()
    (base / "a" / "out" / "evil.xsd").write_text(
        schema_text('<xs:element name="decoy"/>'), encoding="utf-8"
    )
    real = base / "real.xsd"
    real.write_text(
        schema_text('<xs:include schemaLocation="out/evil.xsd"/>'), encoding="utf-8"
    )
    link_or_skip(base / "a" / "link.xsd", real)
    link_or_skip(base / "b" / "link.xsd", real)
    link_or_skip(base / "b" / "out", outside, directory=True)
    root = base / "root.xsd"
    root.write_text(
        schema_text(
            '<xs:include schemaLocation="a/link.xsd"/>'
            '<xs:include schemaLocation="b/link.xsd"/>'
        ),
        encoding="utf-8",
    )
    assert compiled_elements(root) == {"decoy", "outside"}
    with pytest.raises(TemplateValidationError) as error:
        _guard_local_references(root)
    assert error.value.code == "forbidden_schema_reference"
    assert str(tmp_path) not in str(error.value)
