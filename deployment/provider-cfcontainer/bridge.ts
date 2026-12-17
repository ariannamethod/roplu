// Run on loopback only. The bridge never receives the signing key.
export default {
  async fetch(request: Request, env: {CONTAINERS: Fetcher}) {
    if (request.method!=="POST" || new URL(request.url).pathname!=="/v1/lease" || !request.headers.has("X-Roplu-Mac")) {
      return new Response(null,{status:404});
    }
    return env.CONTAINERS.fetch(request);
  }
};
