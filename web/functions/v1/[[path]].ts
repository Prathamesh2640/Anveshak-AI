import { type Env, proxy } from "../_lib/proxy";

export const onRequest = ({ request, env }: { request: Request; env: Env }) =>
  proxy(request, env, (url, init) => fetch(url, init));
