// POST helper that sends the CSRF token and asks for JSON answers.
export function csrfToken() {
  const meta = document.querySelector('meta[name="csrf-token"]');
  return meta ? meta.getAttribute("content") || "" : "";
}

export async function post(url, body) {
  const headers = { Accept: "application/json", "X-CSRF-Token": csrfToken() };
  const response = await fetch(url, { method: "POST", headers, body, credentials: "same-origin" });
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  return { ok: response.ok, status: response.status, data, response };
}

export function errorMessage(result) {
  return (result.data && result.data.message) || `HTTP ${result.status}`;
}
