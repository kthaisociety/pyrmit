const ACCESS_TOKEN_KEY = 'pyrmit_access_token';

// Development trade-off: storing the bearer token in localStorage keeps the
// frontend simple, but any XSS bug would make the token readable by scripts.
export function getStoredAccessToken(): string | null {
  if (typeof window === 'undefined') {
    return null;
  }
  return window.localStorage.getItem(ACCESS_TOKEN_KEY);
}

export function storeAccessToken(token: string) {
  window.localStorage.setItem(ACCESS_TOKEN_KEY, token);
}

export function clearAccessToken() {
  window.localStorage.removeItem(ACCESS_TOKEN_KEY);
}

export function getAuthHeaders(headers?: HeadersInit): Headers {
  const nextHeaders = new Headers(headers);
  const token = getStoredAccessToken();
  if (token) {
    nextHeaders.set('Authorization', `Bearer ${token}`);
  }
  return nextHeaders;
}

export async function authFetch(input: RequestInfo | URL, init: RequestInit = {}) {
  const tokenSent = getStoredAccessToken();
  const response = await fetch(input, {
    ...init,
    credentials: 'include',
    headers: getAuthHeaders(init.headers),
  });

  if (response.status === 401 && typeof window !== 'undefined') {
    const url = input instanceof Request ? input.url : String(input);
    const path = new URL(url, window.location.href).pathname.replace(/\/$/, '');
    if (!['/api/auth/token', '/api/auth/signin', '/api/auth/signup'].includes(path)) {
      // A late 401 for an old token must not erase a newer login (e.g. from another tab).
      const currentToken = getStoredAccessToken();
      if (currentToken === null || currentToken === tokenSent) {
        clearAccessToken();
        if (window.location.pathname !== '/auth') {
          window.location.assign('/auth');
        }
      }
    }
  }

  return response;
}
