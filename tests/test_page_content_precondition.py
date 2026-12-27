import pytest
from fastapi import HTTPException

from sp.server import api


@pytest.mark.parametrize('path', ['/Page/Page.md', '/Page/Page.txt', '/Page'])
def test_content_hash_precondition_matches_the_page_read(tmp_path, monkeypatch, path):
    page = tmp_path / 'Page' / 'Page.md'
    page.parent.mkdir()
    page.write_text('original', encoding='utf-8')
    monkeypatch.setattr(api.vault_state, 'get_root', lambda: tmp_path)
    monkeypatch.setattr(api.config, '_vault_db_path', lambda: None)
    monkeypatch.setattr(api.app_indexer, 'index_page', lambda *args, **kwargs: None)

    loaded = api.file_read(api.FileReadPayload(path=path))
    result = api.file_write(
        api.FileWritePayload(path=path, content='edited'),
        if_match=f"sha256:{loaded['content_sha256']}",
        user=None,
    )
    assert result['ok']
    assert page.read_text(encoding='utf-8') == 'edited'

    with pytest.raises(HTTPException) as error:
        api.file_write(
            api.FileWritePayload(path=path, content='outdated edit'),
            if_match=f"sha256:{loaded['content_sha256']}",
            user=None,
        )
    assert error.value.status_code == 409
    assert page.read_text(encoding='utf-8') == 'edited'
