import httpx
import respx


def test_signup_login_and_me(client, auth):
    me = client.get("/api/auth/me", headers=auth).json()
    assert me["email"] == "dev@example.com" and me["totp_enabled"] is False
    assert (
        client.post("/api/auth/login", json={"email": "dev@example.com", "password": "nope"}).status_code
        == 401
    )
    assert client.get("/api/auth/me").status_code == 401


@respx.mock
def test_connection_never_returns_credential(client, auth):
    respx.get("https://api.supabase.com/v1/projects").mock(return_value=httpx.Response(200, json=[]))
    resp = client.post(
        "/api/connections",
        headers=auth,
        json={"provider": "supabase", "label": "personal", "credential": {"access_token": "sbp_secret"}},
    )
    assert resp.status_code == 201
    assert "sbp_secret" not in resp.text and "credential" not in resp.json()
    listed = client.get("/api/connections", headers=auth).text
    assert "sbp_secret" not in listed


@respx.mock
def test_bad_credential_is_rejected(client, auth):
    respx.get("https://api.supabase.com/v1/projects").mock(return_value=httpx.Response(401))
    resp = client.post(
        "/api/connections", headers=auth, json={"provider": "supabase", "credential": {"access_token": "bad"}}
    )
    assert resp.status_code == 400


def test_project_resources_and_dependencies(client, auth):
    p = client.post("/api/projects", headers=auth, json={"name": "rag", "smart_link_slug": "rag"}).json()
    api = client.post(
        f"/api/projects/{p['id']}/resources",
        headers=auth,
        json={"provider": "render", "kind": "web_service", "name": "api", "url": "https://api.onrender.com"},
    ).json()
    db = client.post(
        f"/api/projects/{p['id']}/resources",
        headers=auth,
        json={
            "provider": "qdrant",
            "kind": "vector_db",
            "name": "vectors",
            "url": "https://q.cloud.qdrant.io",
        },
    ).json()
    resp = client.patch(f"/api/resources/{api['id']}", headers=auth, json={"depends_on": [db["id"]]})
    assert resp.status_code == 200
    cycle = client.patch(f"/api/resources/{db['id']}", headers=auth, json={"depends_on": [api["id"]]})
    assert cycle.status_code == 400 and "cycle" in cycle.json()["detail"]
    project = client.get(f"/api/projects/{p['id']}", headers=auth).json()
    assert len(project["resources"]) == 2
    assert project["resources"][0]["state"]["state"] == "unknown"


def test_slug_must_be_unique(client, auth):
    client.post("/api/projects", headers=auth, json={"name": "a", "smart_link_slug": "demo"})
    assert (
        client.post("/api/projects", headers=auth, json={"name": "b", "smart_link_slug": "demo"}).status_code
        == 409
    )


def test_other_users_cannot_see_projects(client, auth):
    p = client.post("/api/projects", headers=auth, json={"name": "mine"}).json()
    other = client.post(
        "/api/auth/signup", json={"email": "x@example.com", "password": "another long pw"}
    ).json()
    resp = client.get(f"/api/projects/{p['id']}", headers={"Authorization": f"Bearer {other['token']}"})
    assert resp.status_code == 404


def test_advisor_warns_about_fixed_expiry(client, auth):
    p = client.post("/api/projects", headers=auth, json={"name": "x"}).json()
    client.post(
        f"/api/projects/{p['id']}/resources",
        headers=auth,
        json={"provider": "render", "kind": "postgres", "name": "db", "external_id": "dpg-1"},
    )
    events = client.get("/api/events", headers=auth).json()
    assert any(e["type"] == "advisor" and "30" in e["payload"]["detail"] for e in events)


def test_rules_endpoint_lists_sources(client):
    rules = client.get("/api/rules").json()
    assert all(r["source_url"].startswith("https://") for r in rules)


def test_delete_account_removes_everything(client, auth):
    client.post("/api/projects", headers=auth, json={"name": "x"})
    assert client.delete("/api/auth/me", headers=auth).status_code == 204
    assert client.get("/api/auth/me", headers=auth).status_code == 401
