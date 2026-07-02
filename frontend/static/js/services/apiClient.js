export let API_BASE_URL = window.location.origin;

function candidateBaseUrls() {
  const bases = [];
  const origin = window.location.origin;
  if (origin && origin !== 'null' && origin.startsWith('http')) bases.push(origin);
  if (window.location.hostname && window.location.hostname !== '127.0.0.1' && window.location.hostname !== 'localhost') {
    bases.push(`${window.location.protocol}//${window.location.hostname}:8000`);
  }
  bases.push('http://127.0.0.1:8000', 'http://localhost:8000');
  return [...new Set(bases.filter(Boolean))];
}

export async function api(path, opts = {}) {
  let lastError = null;
  for (const baseUrl of candidateBaseUrls()) {
    try {
      const response = await fetch(baseUrl + path, opts);
      if (!response.ok) {
        lastError = new Error(await response.text());
        continue;
      }
      API_BASE_URL = baseUrl;
      return response.json();
    } catch (error) {
      lastError = error;
    }
  }
  throw lastError || new Error('Backend API unavailable');
}