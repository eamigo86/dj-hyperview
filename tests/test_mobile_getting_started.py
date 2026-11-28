"""The mobile getting-started guide keeps the steps that were run end to end."""

from pathlib import Path

DOCS = Path(__file__).parents[1] / "docs"
GUIDE = DOCS / "mobile-getting-started.md"


def test_guide_creates_the_app_from_the_sdk_57_template() -> None:
    """The create command pins the blank TypeScript template to Expo SDK 57.

    The unpinned template now creates an SDK 58 project, which the SDK 57 matrix
    would only partly downgrade.
    """
    guide = GUIDE.read_text(encoding="utf-8")

    assert "--template expo-template-blank-typescript@sdk-57" in guide
    assert "--template blank-typescript " not in guide


def test_guide_installs_the_type_packages_hyperview_sources_need() -> None:
    """The guide adds the type packages that Hyperview's TypeScript sources import."""
    guide = GUIDE.read_text(encoding="utf-8")

    assert (
        "corepack yarn add -D @types/lodash@^4.17.20 @types/url-parse@^1.4.11" in guide
    )


def test_guide_entrypoint_is_the_quickstart_screen() -> None:
    """The shell loads the screen that the quickstart serves."""
    guide = GUIDE.read_text(encoding="utf-8")
    quickstart = (DOCS / "quickstart.md").read_text(encoding="utf-8")

    assert "EXPO_PUBLIC_API_URL=http://127.0.0.1:8000/hyperview/home/" in guide
    assert '"hyperview/home/"' in quickstart


def test_guide_shell_keeps_the_screen_inside_the_safe_area() -> None:
    """The shell wraps Hyperview in a SafeAreaView so the status bar cannot cover it."""
    guide = GUIDE.read_text(encoding="utf-8")

    assert "<SafeAreaView style={{ flex: 1 }}>" in guide


def test_guide_records_the_android_emulator_run() -> None:
    """The guide states the Android emulator result and the commands that run it."""
    guide = GUIDE.read_text(encoding="utf-8")

    assert "Android emulator (API 35," in guide
    assert "corepack yarn expo start --go --android" in guide
    assert "corepack yarn expo run:android" in guide
    assert "physical device has not been tried" in guide
    assert "the Android emulator have not been tried" not in guide


def test_guide_names_the_android_emulator_host_and_django_allowed_hosts() -> None:
    """The guide tells Android users to allow the emulator host in Django."""
    guide = GUIDE.read_text(encoding="utf-8")

    assert "EXPO_PUBLIC_API_URL=http://10.0.2.2:8000/hyperview/home/" in guide
    assert 'ALLOWED_HOSTS = ["10.0.2.2"]' in guide
    assert "JDK 17" in guide
