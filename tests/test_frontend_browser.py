import json
import threading
from urllib.parse import urlsplit
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright


class QuietStaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.fixture
def frontend_server():
    frontend_dir = Path(__file__).resolve().parents[1] / "frontend"

    class Handler(QuietStaticHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(frontend_dir), **kwargs)

        def translate_path(self, path):
            # Match the production FastAPI mount: /static/<asset> is served
            # from the frontend directory, while / serves index.html.
            if path.startswith("/static/"):
                path = path.removeprefix("/static")
            return super().translate_path(path)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_browser_login_workspace_upload_streamed_answer_and_citation(
    frontend_server,
):
    documents = []
    organizations = []
    uploaded = []
    stream_requests = [0]

    def api_mock(route):
        request = route.request
        path = urlsplit(request.url).path.removeprefix("/api/v1").rstrip("/")
        method = request.method

        if path == "/auth/login" and method == "POST":
            route.fulfill(
                json={
                    "access_token": "browser-access",
                    "refresh_token": "browser-refresh",
                },
            )
        elif path.endswith("/auth/me"):
            route.fulfill(
                json={
                    "id": 7,
                    "full_name": "Browser Tester",
                    "email": "browser@example.com",
                },
            )
        elif path == "/organizations" and method == "GET":
            # Use an explicit JSON body so the browser test exercises the same
            # list contract declared by GET /api/v1/organizations.
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(organizations),
            )
        elif path == "/organizations" and method == "POST":
            organizations[:] = [{"id": 11, "name": "Browser Demo"}, {"id": 12, "name": "Second Workspace"}]
            route.fulfill(
                status=201,
                content_type="application/json",
                body=json.dumps(organizations[0]),
            )
        elif path.endswith("/organizations/11/members") or path.endswith("/organizations/12/members"):
            route.fulfill(json=[{"user_id": 7, "role": "owner"}])
        elif (path.endswith("/organizations/11/documents") or path.endswith("/organizations/12/documents")) and method == "GET":
            organization_documents = (
                documents if path.endswith("/organizations/11/documents") else []
            )
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(organization_documents),
            )
        elif path.endswith("/organizations/11/documents/upload") and method == "POST":
            uploaded.append(request.headers.get("content-type", ""))
            documents[:] = [
                {
                    "id": 21,
                    "name": "demo.pdf",
                    "file_size": 128,
                    "page_count": 1,
                    "version": 1,
                    "status": "ready",
                }
            ]
            route.fulfill(json=documents[0], status=201)
        elif path.endswith("/organizations/11/query/stream"):
            stream_requests[0] += 1
            if stream_requests[0] == 1:
                route.fulfill(
                    status=200,
                    content_type="text/event-stream",
                    body=(
                        'event: token\ndata: {"delta":"Answer grounded in demo.pdf."}\n\n'
                        'event: done\ndata: {"answer":"Answer grounded in demo.pdf.",'
                        '"sources":[{"citation_index":1,"document_id":21,'
                        '"document_name":"demo.pdf","chunk_id":34,"chunk_index":0,'
                        '"page_start":1,"page_end":1,"score":0.95}]}\n\n'
                    ),
                )
            else:
                route.fulfill(
                    status=200,
                    content_type="text/event-stream",
                    body='event: token\ndata: {"delta":"Partial answer"}\n\n',
                )
        elif path.endswith("/organizations/11/documents/21/chunks/34"):
            route.fulfill(
                json={
                    "chunk_index": 0,
                    "page_start": 1,
                    "page_end": 1,
                    "text": "The source passage used for this answer.",
                }
            )
        elif path.endswith("/auth/logout"):
            route.fulfill(status=204, body="")
        else:
            route.fulfill(
                status=404,
                json={"detail": f"Unexpected API request: {method} {path}"},
            )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        browser_diagnostics = []
        page.on("pageerror", lambda error: browser_diagnostics.append(f"pageerror: {error}"))
        page.on(
            "console",
            lambda message: browser_diagnostics.append(
                f"console {message.type}: {message.text}"
            ) if message.type == "error" else None,
        )
        page.on(
            "requestfailed",
            lambda request: browser_diagnostics.append(
                f"requestfailed: {request.method} {request.url}: "
                f"{request.failure}"
            ),
        )
        page.route("**/api/v1/**", api_mock)
        try:
            page.goto(frontend_server, wait_until="domcontentloaded")
            assert page.locator("html").evaluate(
                "element => getComputedStyle(element).colorScheme"
            ) == "light"
            assert page.locator("body").evaluate(
                "element => getComputedStyle(element).backgroundColor"
            ) == "rgb(245, 248, 253)"
            assert page.locator("html").evaluate(
                "element => getComputedStyle(element).getPropertyValue('--muted').trim()"
            ) == "#52657f"
            assert page.locator("script[src='/static/app.js']").count() == 1
            assert page.locator("#password").evaluate("element => element.minLength") == 1
            page.locator("#auth-switch").click()
            assert page.locator("#password").evaluate("element => element.minLength") == 8
            page.locator("#auth-switch").click()
            assert page.locator("#password").evaluate("element => element.minLength") == 1
            page.get_by_label("Email address").fill("browser@example.com")
            page.get_by_label("Password").fill("StrongPass123!")
            page.get_by_role("button", name="Continue").click()
            page.wait_for_function(
                "() => !document.querySelector('#app-shell').classList.contains('hidden') "
                "|| Boolean(document.querySelector('#auth-error').textContent.trim())"
            )
            assert page.locator("#app-shell").is_visible(), (
                "Frontend login did not reach the workspace. "
                f"Auth error: {page.locator('#auth-error').text_content()!r}. "
                f"Browser diagnostics: {browser_diagnostics!r}"
            )

            page.locator("#new-org").click()
            page.locator("#org-dialog[open]").wait_for(state="visible")
            page.locator("#org-name").fill("Browser Demo")
            page.get_by_role("button", name="Create workspace").last.click()
            page.wait_for_function(
                "document.querySelector('#context-org')?.textContent === 'Browser Demo'"
            )
            page.wait_for_function(
                "() => document.querySelector('#document-list')?.textContent.includes('No documents yet.') "
                "&& document.querySelector('#toast')?.textContent === 'Workspace created.'"
            )
            assert page.locator("#toast").text_content() == "Workspace created."
            assert not browser_diagnostics

            page.get_by_role("button", name="Knowledge library").click()
            page.locator("#file-input").set_input_files(
                {
                    "name": "demo.pdf",
                    "mimeType": "application/pdf",
                    "buffer": b"%PDF-1.4 browser smoke fixture",
                }
            )
            page.get_by_text("demo.pdf", exact=True).wait_for()
            assert uploaded, "The browser did not submit the document upload"

            page.get_by_role("button", name="Ask NEXORA").click()
            page.locator("#question").fill("What does the demo document say?")
            page.get_by_role("button", name="Send question").click()
            page.get_by_text("Answer grounded in demo.pdf.").wait_for()
            page.get_by_role("button", name="Open cited passage").click()
            page.get_by_text("The source passage used for this answer.").wait_for()
            # Close the citation dialog before interacting with the workspace header.
            page.locator("#source-close").click()
            page.locator("#source-dialog").wait_for(state="hidden")

            page.locator("#question").fill("Ask a second question")
            page.get_by_role("button", name="Send question").click()
            page.get_by_text(
                "The answer stream ended before completion. Please try again."
            ).wait_for()

            page.locator("#org-select").select_option("12")
            page.wait_for_function(
                "document.querySelector('#context-org')?.textContent === 'Second Workspace'"
            )
            page.get_by_text("Your knowledge, connected.").wait_for()
            assert page.locator("#sources").locator(".source-card").count() == 0

            page.set_viewport_size({"width": 900, "height": 900})
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )

            page.set_viewport_size({"width": 390, "height": 844})
            assert page.locator("#org-select").is_visible()
            assert page.get_by_role("button", name="Ask NEXORA").is_visible()
            assert page.get_by_role("button", name="Knowledge library").is_visible()
            assert page.get_by_role("button", name="Sign out").is_visible()
            assert page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"
            )
            assert page.get_by_role("log", name="Conversation").is_visible()
            page.get_by_role("button", name="Sign out").click()
            page.locator("#auth-screen").wait_for(state="visible")
        finally:
            browser.close()

def test_parallel_unauthorized_requests_share_one_refresh_rotation(frontend_server):
    refresh_calls = [0]
    protected_requests = {"documents": 0, "members": 0}
    protected_responses = []

    def api_mock(route):
        request = route.request
        path = urlsplit(request.url).path.removeprefix("/api/v1").rstrip("/")
        method = request.method

        if path == "/auth/login" and method == "POST":
            route.fulfill(
                json={
                    "access_token": "browser-access",
                    "refresh_token": "browser-refresh",
                }
            )
        elif path == "/auth/me":
            route.fulfill(
                json={
                    "id": 7,
                    "full_name": "Refresh Tester",
                    "email": "refresh@example.com",
                }
            )
        elif path == "/organizations" and method == "GET":
            route.fulfill(json=[{"id": 11, "name": "Browser Demo"}])
        elif path == "/auth/refresh" and method == "POST":
            refresh_calls[0] += 1
            route.fulfill(
                json={
                    "access_token": "refreshed-access",
                    "refresh_token": "refreshed-refresh",
                }
            )
        elif path == "/organizations/11/documents" and method == "GET":
            protected_requests["documents"] += 1
            if request.headers.get("authorization") == "Bearer browser-access":
                route.fulfill(status=401, json={"detail": "Expired access token"})
            else:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps([]),
                )
        elif path == "/organizations/11/members" and method == "GET":
            protected_requests["members"] += 1
            if request.headers.get("authorization") == "Bearer browser-access":
                route.fulfill(status=401, json={"detail": "Expired access token"})
            else:
                route.fulfill(json=[{"user_id": 7, "role": "owner"}])
        else:
            route.fulfill(
                status=404,
                json={"detail": f"Unexpected API request: {method} {path}"},
            )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/api/v1/**", api_mock)

        def capture_protected_response(response):
            if "/organizations/11/" not in response.url:
                return
            try:
                payload = response.json()
            except Exception:
                payload = "<non-JSON response>"
            protected_responses.append(
                {
                    "url": response.url,
                    "status": response.status,
                    "content_type": response.headers.get("content-type"),
                    "payload_type": type(payload).__name__,
                    "payload": payload,
                }
            )

        page.on("response", capture_protected_response)
        try:
            page.goto(frontend_server, wait_until="domcontentloaded")
            page.get_by_label("Email address").fill("refresh@example.com")
            page.get_by_label("Password").fill("StrongPass123!")
            page.get_by_role("button", name="Continue").click()
            page.wait_for_function(
                "() => document.querySelector('#context-org')?.textContent === 'Browser Demo'"
            )
            page.wait_for_function(
                "() => document.querySelector('#document-list')?.textContent.includes('No documents yet.') "
                "|| Boolean(document.querySelector('#auth-error')?.textContent.trim())"
            )
            assert page.locator("#document-list").get_by_text(
                "No documents yet.", exact=False
            ).count() == 1, (
                "Workspace bootstrap did not finish loading the empty document list. "
                f"App visible: {page.locator('#app-shell').is_visible()}; "
                f"auth error: {page.locator('#auth-error').text_content()!r}; "
                f"toast: {page.locator('#toast').text_content()!r}; "
                f"refresh calls: {refresh_calls[0]}; "
                f"protected requests: {protected_requests!r}; "
                f"protected responses: {protected_responses!r}"
            )
            assert page.locator("#app-shell").is_visible()
            assert refresh_calls[0] == 1
            assert protected_requests == {"documents": 2, "members": 2}
        finally:
            browser.close()


@pytest.mark.parametrize(
    ("case_name", "doc_status", "doc_content_type", "doc_body", "members_override", "expected_error"),
    [
        (
            "html_response",
            200,
            "text/html",
            "<html><body>Proxy error</body></html>",
            None,
            "Unexpected server response (text/html).",
        ),
        (
            "empty_json_body",
            200,
            "application/json",
            "",
            None,
            "Invalid JSON response from server.",
        ),
        (
            "malformed_json_body",
            200,
            "application/json",
            "{not-valid-json",
            None,
            "Invalid JSON response from server.",
        ),
        (
            "invalid_docs_shape",
            200,
            "application/json",
            json.dumps({"items": []}),
            None,
            "Unexpected document list response from server.",
        ),
        (
            "invalid_members_shape",
            200,
            "application/json",
            json.dumps([]),
            {"members": []},
            "Unexpected member list response from server.",
        ),
    ],
)
def test_json_endpoints_reject_unexpected_responses_without_corrupting_docs(
    frontend_server,
    case_name,
    doc_status,
    doc_content_type,
    doc_body,
    members_override,
    expected_error,
):
    doc_calls = [0]
    initial_docs = [
        {
            "id": 21,
            "name": "existing.pdf",
            "file_size": 128,
            "page_count": 1,
            "version": 1,
            "status": "ready",
        }
    ]

    def api_mock(route):
        request = route.request
        path = urlsplit(request.url).path.removeprefix("/api/v1").rstrip("/")
        method = request.method

        if path == "/auth/login" and method == "POST":
            route.fulfill(
                json={
                    "access_token": "browser-access",
                    "refresh_token": "browser-refresh",
                }
            )
        elif path == "/auth/me":
            route.fulfill(
                json={
                    "id": 7,
                    "full_name": "Robustness Tester",
                    "email": "robust@example.com",
                }
            )
        elif path == "/organizations" and method == "GET":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps([{"id": 11, "name": "Browser Demo"}]),
            )
        elif path == "/organizations/11/members" and method == "GET":
            payload = (
                members_override
                if doc_calls[0] > 1 and members_override is not None
                else [{"user_id": 7, "role": "owner"}]
            )
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(payload),
            )
        elif path == "/organizations/11/documents" and method == "GET":
            doc_calls[0] += 1
            if doc_calls[0] == 1:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(initial_docs),
                )
            else:
                route.fulfill(
                    status=doc_status,
                    content_type=doc_content_type,
                    body=doc_body,
                )
        else:
            route.fulfill(
                status=404,
                json={"detail": f"Unexpected API request: {method} {path}"},
            )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/api/v1/**", api_mock)
        try:
            page.goto(frontend_server, wait_until="domcontentloaded")
            page.get_by_label("Email address").fill("robust@example.com")
            page.get_by_label("Password").fill("StrongPass123!")
            page.get_by_role("button", name="Continue").click()
            page.wait_for_function(
                "() => document.querySelector('#context-org')?.textContent === 'Browser Demo'"
            )
            page.get_by_role("button", name="Knowledge library").click()
            page.get_by_text("existing.pdf", exact=True).wait_for()

            page.locator("#reload-docs").click()
            page.wait_for_function(
                "expected => document.querySelector('#toast')?.textContent === expected",
                arg=expected_error,
            )
            assert page.locator("#toast").text_content() == expected_error
            assert page.locator("#doc-count").text_content() == "1"
            assert page.get_by_text("existing.pdf", exact=True).count() == 1
        finally:
            browser.close()


def test_concurrent_upload_and_api_401_share_one_refresh_rotation(frontend_server):
    refresh_calls = [0]
    upload_calls = [0]
    document_calls = [0]
    expire_access = [False]
    documents = []

    def api_mock(route):
        request = route.request
        path = urlsplit(request.url).path.removeprefix("/api/v1").rstrip("/")
        method = request.method
        auth_header = request.headers.get("authorization")

        if path == "/auth/login" and method == "POST":
            route.fulfill(
                json={
                    "access_token": "browser-access",
                    "refresh_token": "browser-refresh",
                }
            )
        elif path == "/auth/me":
            route.fulfill(
                json={
                    "id": 7,
                    "full_name": "Upload Refresh Tester",
                    "email": "upload-refresh@example.com",
                }
            )
        elif path == "/organizations" and method == "GET":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps([{"id": 11, "name": "Browser Demo"}]),
            )
        elif path == "/auth/refresh" and method == "POST":
            payload = request.post_data_json or {}
            if payload.get("refresh_token") != "browser-refresh" or refresh_calls[0] >= 1:
                route.fulfill(status=401, json={"detail": "Invalid refresh token"})
            else:
                refresh_calls[0] += 1
                route.fulfill(
                    json={
                        "access_token": "refreshed-access",
                        "refresh_token": "refreshed-refresh",
                    }
                )
        elif path == "/organizations/11/members" and method == "GET":
            if expire_access[0] and auth_header == "Bearer browser-access":
                route.fulfill(status=401, json={"detail": "Expired access token"})
            else:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps([{"user_id": 7, "role": "owner"}]),
                )
        elif path == "/organizations/11/documents" and method == "GET":
            document_calls[0] += 1
            if expire_access[0] and auth_header == "Bearer browser-access":
                route.fulfill(status=401, json={"detail": "Expired access token"})
            else:
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(documents),
                )
        elif path == "/organizations/11/documents/upload" and method == "POST":
            upload_calls[0] += 1
            if auth_header == "Bearer browser-access":
                route.fulfill(status=401, json={"detail": "Expired access token"})
            else:
                documents[:] = [
                    {
                        "id": 22,
                        "name": "concurrent.pdf",
                        "file_size": 5,
                        "page_count": 1,
                        "version": 1,
                        "status": "ready",
                    }
                ]
                route.fulfill(
                    status=201,
                    content_type="application/json",
                    body=json.dumps(documents[0]),
                )
        else:
            route.fulfill(
                status=404,
                json={"detail": f"Unexpected API request: {method} {path}"},
            )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.route("**/api/v1/**", api_mock)
        try:
            page.goto(frontend_server, wait_until="domcontentloaded")
            page.get_by_label("Email address").fill("upload-refresh@example.com")
            page.get_by_label("Password").fill("StrongPass123!")
            page.get_by_role("button", name="Continue").click()
            page.wait_for_function(
                "() => document.querySelector('#context-org')?.textContent === 'Browser Demo'"
            )
            page.get_by_role("button", name="Knowledge library").click()
            page.get_by_text("No documents yet.", exact=False).wait_for()

            expire_access[0] = True
            page.evaluate(
                """() => {
                    const dt = new DataTransfer();
                    dt.items.add(new File([new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d])], 'concurrent.pdf', { type: 'application/pdf' }));
                    const input = document.getElementById('file-input');
                    input.files = dt.files;
                    input.dispatchEvent(new Event('change'));
                    document.getElementById('reload-docs').click();
                }"""
            )
            page.get_by_text("concurrent.pdf", exact=True).wait_for()
            assert page.locator("#app-shell").is_visible()
            assert refresh_calls[0] == 1
            assert upload_calls[0] == 2
            assert document_calls[0] >= 3
        finally:
            browser.close()

