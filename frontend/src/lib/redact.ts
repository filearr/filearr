// Removes what must not reach a public bug report from one line of text.

// Every pattern below is linear on its own input: a repeated part is either
// bounded ({0,n}) or anchored by a fixed token before it, so no input makes
// one search position re-scan the rest of the string.

// A browse route inside text keeps its library id; the folder path after it
// (encoded or not) is a real file path.
const BROWSE = /(#\/browse\/[^/\s?#]{0,100}\/)[^\s)'"]+/g;
// "?…" glued to something (a URL or a hash route), up to whitespace. A stack
// frame's ":line:col)" after the query is kept, so the frame still points
// somewhere. A sentence's "? " has nothing glued after it and survives.
const QUERY = /(?<=\S)\?\S+/g;
const FRAME_TAIL = /(?::\d{1,10}){1,2}\)?$|\)$/;
// scheme://user:pass@host -> scheme://[redacted]@host
const USERINFO = /\b([a-z][a-z\d+.-]{0,20}:\/\/)[^\s/@]+@/gi;
// A secret-looking name: token, key, apikey, password, passwd, secret, alone
// or as the last part of a longer name (csrf_token, session_key).
const NAME = String.raw`(?:[\w-]{0,40}[_-])?(?:token|key|apikey|password|passwd|secret)`;
// "api_key": "…" in a JSON body that ended up in a message.
const JSON_SECRET = new RegExp(String.raw`("${NAME}"\s{0,10}:\s{0,10})"(?:[^"\\]|\\.)*"`, "gi");
// name=value (query fragments, log lines). Only `=`: a bare "key: not found"
// or "Unexpected token: <" is prose, not a secret.
const SECRET = new RegExp(String.raw`\b(${NAME}\b\s{0,10}=\s{0,10})[^\s&;,)'"]+`, "gi");
// The colon form only for header-style names: X-…-Key, X-…-Token.
const HEADER_SECRET = /\b(X-[\w-]{0,40}-(?:Key|Token)\s{0,10}:\s{0,10})[^\s,;]+/gi;
const AUTHORIZATION = /\bAuthorization\b\s{0,10}[:=]\s{0,10}(?:(?:Bearer|Basic|Token)\s{1,10})?[^\s,;]+/gi;
// A cookie header's value runs to the end of the line.
const COOKIE = /\b((?:Set-)?Cookie\s{0,10}:)[^\r\n]*/gi;
const BEARER = /\bBearer\s{1,10}[\w.~+/=-]+/gi;

/** Remove browse paths, URL query strings, URL credentials and token-like
 *  values from one line of text. */
export function redact(text: string): string {
  return text
    .replace(BROWSE, "$1…")
    .replace(QUERY, (q) => q.match(FRAME_TAIL)?.[0] ?? "")
    .replace(USERINFO, "$1[redacted]@")
    .replace(AUTHORIZATION, "Authorization: [redacted]")
    .replace(COOKIE, "$1 [redacted]")
    .replace(BEARER, "Bearer [redacted]")
    .replace(HEADER_SECRET, "$1[redacted]")
    .replace(JSON_SECRET, '$1"[redacted]"')
    .replace(SECRET, "$1[redacted]");
}
