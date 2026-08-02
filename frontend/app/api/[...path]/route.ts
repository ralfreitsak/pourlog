const API_URL = (
  process.env.API_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  "https://pourlog-production.up.railway.app"
).replace(/\/$/, "");

async function proxy(request: Request): Promise<Response> {
  const incomingUrl = new URL(request.url);
  const upstreamPath = incomingUrl.pathname.replace(/^\/api/, "") || "/";
  const upstreamUrl = `${API_URL}${upstreamPath}${incomingUrl.search}`;
  const headers = new Headers();

  for (const name of ["authorization", "content-type", "cookie", "accept", "if-none-match"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }

  const upstream = await fetch(upstreamUrl, {
    method: request.method,
    headers,
    body: request.method === "GET" || request.method === "HEAD"
      ? undefined
      : await request.arrayBuffer(),
    redirect: "manual",
    cache: "no-store",
  });

  const responseHeaders = new Headers({
    "Cache-Control": upstream.headers.get("cache-control") || "no-store",
    "Content-Type": upstream.headers.get("content-type") || "application/json; charset=utf-8",
  });
  const etag = upstream.headers.get("etag");
  if (etag) responseHeaders.set("ETag", etag);
  const setCookie = upstream.headers.get("set-cookie");
  if (setCookie) responseHeaders.set("Set-Cookie", setCookie);

  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: responseHeaders,
  });
}

export const GET = proxy;
export const POST = proxy;
export const PATCH = proxy;
export const DELETE = proxy;
export const OPTIONS = proxy;
