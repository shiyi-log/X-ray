from pathlib import Path

CONFIG = Path(__file__).resolve().parents[2] / "deploy/nginx/frontend.conf"


def test_missing_module_does_not_fall_back_to_application_shell():
    source = CONFIG.read_text()
    for path in ("/js/", "/jse/"):
        assert f"location ^~ {path} {{ try_files $uri =404; }}" in source
    assert "location / { try_files $uri $uri/ /index.html; }" in source
    index = source.split("location = /index.html {", 1)[1].split("}", 1)[0]
    assert 'add_header Cache-Control "no-store" always;' in index
