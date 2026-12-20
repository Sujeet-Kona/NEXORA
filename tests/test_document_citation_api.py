from backend.db.models import (
    Document,
    DocumentChunk,
    DocumentGenerationChunk,
    DocumentProcessingGeneration,
    DocumentStatus,
)


def _register_and_login(client, email, name):
    registered = client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": name, "password": "StrongPass123!"},
    )
    assert registered.status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPass123!"},
    )
    assert login.status_code == 200
    return login.json()["access_token"]


def test_chunk_preview_returns_only_the_callers_active_document_chunk(client, session_factory):
    token = _register_and_login(
        client,
        "citation-owner@example.com",
        "Citation Owner",
    )
    headers = {"Authorization": f"Bearer {token}"}
    organization = client.post(
        "/api/v1/organizations",
        json={"name": "Citation Workspace"},
        headers=headers,
    )
    assert organization.status_code == 201
    organization_id = organization.json()["id"]

    created = client.post(
        f"/api/v1/organizations/{organization_id}/documents",
        json={"name": "policy.pdf"},
        headers=headers,
    )
    assert created.status_code == 201
    document_id = created.json()["id"]

    chunk = DocumentChunk(
        document_id=document_id,
        organization_id=organization_id,
        chunk_index=0,
        page_start=2,
        page_end=2,
        text="The retention period is seven years.",
    )
    db = session_factory()
    try:
        db.add(chunk)
        db.query(Document).filter(Document.id == document_id).update(
            {Document.status: DocumentStatus.READY},
            synchronize_session=False,
        )
        db.commit()
        db.refresh(chunk)
        chunk_id = chunk.id
    finally:
        db.close()

    response = client.get(
        f"/api/v1/organizations/{organization_id}/documents/{document_id}/chunks/{chunk_id}",
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": chunk.id,
        "document_id": document_id,
        "chunk_index": 0,
        "page_start": 2,
        "page_end": 2,
        "text": "The retention period is seven years.",
    }


def test_chunk_preview_rejects_cross_tenant_access(client, session_factory):
    owner_token = _register_and_login(
        client,
        "citation-owner-two@example.com",
        "Citation Owner Two",
    )
    outsider_token = _register_and_login(
        client,
        "citation-outsider@example.com",
        "Citation Outsider",
    )
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    outsider_headers = {"Authorization": f"Bearer {outsider_token}"}

    organization = client.post(
        "/api/v1/organizations",
        json={"name": "Private Citation Workspace"},
        headers=owner_headers,
    ).json()
    document = client.post(
        f"/api/v1/organizations/{organization['id']}/documents",
        json={"name": "private.pdf"},
        headers=owner_headers,
    ).json()
    chunk = DocumentChunk(
        document_id=document["id"],
        organization_id=organization["id"],
        chunk_index=0,
        page_start=1,
        page_end=1,
        text="Private tenant content.",
    )
    db = session_factory()
    try:
        db.add(chunk)
        db.query(Document).filter(Document.id == document["id"]).update(
            {Document.status: DocumentStatus.READY},
            synchronize_session=False,
        )
        db.commit()
        chunk_id = chunk.id
    finally:
        db.close()

    response = client.get(
        f"/api/v1/organizations/{organization['id']}/documents/{document['id']}/chunks/{chunk_id}",
        headers=outsider_headers,
    )

    assert response.status_code == 403



def test_chunk_preview_exposes_only_the_active_generation(client, session_factory):
    token = _register_and_login(
        client,
        "citation-generation@example.com",
        "Citation Generation",
    )
    headers = {"Authorization": f"Bearer {token}"}
    organization = client.post(
        "/api/v1/organizations",
        json={"name": "Generation Citation Workspace"},
        headers=headers,
    ).json()
    document = client.post(
        f"/api/v1/organizations/{organization['id']}/documents",
        json={"name": "versioned.pdf"},
        headers=headers,
    ).json()

    db = session_factory()
    try:
        active_generation = DocumentProcessingGeneration(
            id="active-citation-generation",
            document_id=document["id"],
            organization_id=organization["id"],
            attempt_id="active-attempt",
            status="active",
        )
        staging_generation = DocumentProcessingGeneration(
            id="staging-citation-generation",
            document_id=document["id"],
            organization_id=organization["id"],
            attempt_id="staging-attempt",
            status="staging",
        )
        db.add_all([active_generation, staging_generation])
        db.flush()
        active_chunk = DocumentGenerationChunk(
            generation_id=active_generation.id,
            document_id=document["id"],
            organization_id=organization["id"],
            chunk_index=0,
            page_start=1,
            page_end=1,
            text="This is the active source passage.",
        )
        staging_chunk = DocumentGenerationChunk(
            generation_id=staging_generation.id,
            document_id=document["id"],
            organization_id=organization["id"],
            chunk_index=0,
            page_start=1,
            page_end=1,
            text="This is unpromoted staging content.",
        )
        db.add_all([active_chunk, staging_chunk])
        db.query(Document).filter(Document.id == document["id"]).update(
            {
                Document.active_generation_id: active_generation.id,
                Document.status: DocumentStatus.PROCESSING,
            },
            synchronize_session=False,
        )
        db.commit()
        active_chunk_id = active_chunk.id
        staging_chunk_id = staging_chunk.id
    finally:
        db.close()

    active_response = client.get(
        f"/api/v1/organizations/{organization['id']}/documents/{document['id']}/chunks/{active_chunk_id}",
        headers=headers,
    )
    staging_response = client.get(
        f"/api/v1/organizations/{organization['id']}/documents/{document['id']}/chunks/{staging_chunk_id}",
        headers=headers,
    )

    assert active_response.status_code == 200
    assert active_response.json()["text"] == "This is the active source passage."
    assert staging_response.status_code == 404
