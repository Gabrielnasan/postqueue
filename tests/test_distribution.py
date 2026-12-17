"""Tests for GHCR Docker distribution, compose files, and launcher scripts."""

from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_dockerfile_contains_oci_labels_non_root_user_and_healthcheck() -> None:
    dockerfile = (ROOT_DIR / "Dockerfile").read_text(encoding="utf-8")

    expected_source = 'org.opencontainers.image.source="https://github.com/Gabrielnasan/postqueue"'
    assert expected_source in dockerfile
    assert "COPY app ./app" in dockerfile
    assert "USER appuser" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "http://127.0.0.1:8000/health" in dockerfile


def test_compose_files_define_core_services_media_mounts_and_distroless_tunnel() -> None:
    dev_compose = (ROOT_DIR / "docker-compose.yml").read_text(encoding="utf-8")
    release_compose = (ROOT_DIR / "docker-compose.release.yml").read_text(encoding="utf-8")

    for content in (dev_compose, release_compose):
        for service in ("postgres:", "redis:", "api:", "worker:", "beat:", "cloudflared:"):
            assert service in content
        assert content.count("./media:/app/media") >= 2
        assert 'profiles: ["tunnel"]' in content
        assert 'command: ["tunnel", "--no-autoupdate", "--url", "http://api:8000"]' in content
        assert 'command: ["tunnel", "--no-autoupdate", "run"]' in content

    assert "ghcr.io/gabrielnasan/postqueue:latest" in release_compose
    assert "build:" not in release_compose
    assert "STORAGE_BACKEND: ${STORAGE_BACKEND:-local}" in release_compose

    # Ensure cloudflared never relies on /bin/sh since the upstream image is distroless.
    cloudflared_section = release_compose.split("cloudflared:", 1)[1]
    assert "/bin/sh" not in cloudflared_section


def test_docker_workflow_builds_and_publishes_to_ghcr() -> None:
    workflow_path = ROOT_DIR / ".github" / "workflows" / "docker.yml"
    assert workflow_path.is_file()
    workflow = workflow_path.read_text(encoding="utf-8")

    assert "packages: write" in workflow
    assert "registry: ghcr.io" in workflow
    assert "images: ghcr.io/${{ github.repository }}" in workflow
    assert "push: ${{ github.event_name != 'pull_request' }}" in workflow
    assert "branches:\n      - main" in workflow or "branches:\r\n      - main" in workflow
    assert '"v*"' in workflow


def test_launcher_scripts_and_env_example_are_safe_and_complete() -> None:
    env_example = (ROOT_DIR / ".env.example").read_text(encoding="utf-8")
    assert "POSTQUEUE_IMAGE=ghcr.io/gabrielnasan/postqueue:latest" in env_example
    assert "CLOUDFLARE_TUNNEL_TOKEN=" in env_example
    assert "TOKEN_ENCRYPTION_KEY=change_me_generate_fernet_key" in env_example

    ps1 = (ROOT_DIR / "scripts" / "start.ps1").read_text(encoding="utf-8")
    sh = (ROOT_DIR / "scripts" / "start.sh").read_text(encoding="utf-8")

    assert "docker-compose.release.yml" in ps1
    assert "TOKEN_ENCRYPTION_KEY=" in ps1
    assert "Write-Host $fernetKey" not in ps1
    assert "Write-Host $dbPass" not in ps1

    assert "docker-compose.release.yml" in sh
    assert "TOKEN_ENCRYPTION_KEY=" in sh
    assert 'echo "$FERNET_KEY"' not in sh
    assert 'echo "$DB_PASS"' not in sh
