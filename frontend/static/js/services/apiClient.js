export const API_BASE_URL = window.location.origin;

export async function api(path, opts = {}) {
  const response = await fetch(API_BASE_URL + path, opts);
  if (!response.ok) {
    throw new Error(await response.text());
  }
  return response.json();
}
