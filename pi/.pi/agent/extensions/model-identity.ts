import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

// Tell the model what the serving process says it is running, so "what model
// are you?" is answered from the server's own report rather than from Pi's
// model ID. The ID is only the name a request uses and can be an alias for
// different weights: the Studio serves Qwen4 under "muse-glimmer-30b".
//
// Only llama.cpp servers on loopback or private addresses are asked
// (GET /props, then /v1/models), with the provider's own key, at session start
// and on a model change. The report is cached, so the system prompt stays the
// same between turns and the server's prompt cache is kept.

const TIMEOUT_MS = 3000;
const STATUS_KEY = "model-identity";

type Report = { ok: true; weights: string; build?: string; vision?: boolean; names: string[] }
	| { ok: false; why: string };

function privateHost(host: string): boolean {
	const h = host.replace(/^\[|\]$/g, "");
	if (h === "localhost" || h === "::1") return true;
	const m = h.match(/^(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
	if (!m) return false;
	const [a, b] = [Number(m[1]), Number(m[2])];
	return a === 127 || a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168)
		|| (a === 100 && b >= 64 && b <= 127);
}

function weightsName(path: string): string {
	const file = path.split(/[\\/]/).pop() ?? path;
	return file.replace(/\.gguf$/i, "").replace(/-\d{5}-of-\d{5}$/, "");
}

async function getJson(url: string, key: string | undefined): Promise<{ status: number; body?: any }> {
	const headers: Record<string, string> = { accept: "application/json" };
	if (key) headers.authorization = "Bearer " + key;
	const res = await fetch(url, { headers, signal: AbortSignal.timeout(TIMEOUT_MS) });
	if (!res.ok) return { status: res.status };
	return { status: res.status, body: await res.json() };
}

export async function askServer(baseUrl: string, modelId: string, key: string | undefined): Promise<Report> {
	let origin: URL;
	try { origin = new URL(baseUrl); } catch { return { ok: false, why: "the base URL is not valid" }; }
	if (!/^https?:$/.test(origin.protocol) || !privateHost(origin.hostname)) {
		return { ok: false, why: "the server is not a local llama.cpp server" };
	}
	const root = origin.origin;
	let why = "it did not answer";
	try {
		let props: any;
		for (const path of ["/props?model=" + encodeURIComponent(modelId), "/props"]) {
			const r = await getJson(root + path, key);
			if (r.body && typeof r.body.model_path === "string") { props = r.body; break; }
			why = r.status === 401 || r.status === 403 ? "it refused the provider's key"
				: "it gave no model path (HTTP " + r.status + ")";
		}
		const names = new Set<string>();
		if (!props) {
			// A router behind a queue may pass only /v1/models; use its path for this model if it lists one.
			// The llama.cpp router (b13019) lists no path field; the weights are the
			// --model argument of the instance it launches, in status.args.
			const m = await getJson(root + "/v1/models", key).catch(() => ({ status: 0 } as { status: number; body?: any }));
			const entry = (m.body?.data ?? []).find((d: any) => d?.id === modelId
				|| (Array.isArray(d?.aliases) && d.aliases.includes(modelId)));
			const args: unknown[] = Array.isArray(entry?.status?.args) ? entry.status.args : [];
			const flag = args.findIndex((a) => a === "--model" || a === "-m");
			const path = [entry?.path, entry?.model_path, flag >= 0 ? args[flag + 1] : undefined]
				.find((p: unknown) => typeof p === "string" && /\.gguf$/i.test(p));
			if (!path) return { ok: false, why };
			return { ok: true, weights: weightsName(path), names: [entry.id, ...(Array.isArray(entry.aliases) ? entry.aliases : [])] };
		}
		if (typeof props.model_alias === "string" && props.model_alias) {
			for (const n of props.model_alias.split(",")) if (n.trim()) names.add(n.trim());
		}
		try {
			const m = await getJson(root + "/v1/models", key);
			for (const d of m.body?.data ?? []) {
				if (typeof d?.id === "string") names.add(d.id);
				for (const a of Array.isArray(d?.aliases) ? d.aliases : []) if (typeof a === "string") names.add(a);
			}
		} catch { /* the alias list is optional */ }
		return {
			ok: true,
			weights: weightsName(props.model_path),
			build: typeof props.build_info === "string" ? props.build_info : undefined,
			vision: typeof props.modalities?.vision === "boolean" ? props.modalities.vision : undefined,
			names: [...names],
		};
	} catch (err) {
		return { ok: false, why: err instanceof Error && err.name === "TimeoutError" ? "it timed out" : "it could not be reached" };
	}
}

export function identityText(provider: string, modelId: string, r: Report): string {
	if (!r.ok) {
		return `\n\n## Model identity\nThe model server behind Pi's provider "${provider}" did not report its loaded weights (${r.why}). ` +
			`Pi's model ID "${modelId}" is the name requests use and may be an alias for different weights. ` +
			`If asked what model you are, say that, rather than presenting the ID as the model.`;
	}
	const details = [r.build ? "llama.cpp " + r.build : "", r.vision === undefined ? "" : r.vision ? "with vision" : "text only"]
		.filter(Boolean).join(", ");
	const names = r.names.length ? r.names.join(", ") : modelId;
	return `\n\n## Model identity\nThe model server behind Pi's provider "${provider}" reports that it is running the weights ` +
		`${r.weights}${details ? " (" + details + ")" : ""}, served under the name(s) ${names}. ` +
		`Pi's model ID "${modelId}" is only the name requests use. If asked what model you are, answer from this ` +
		`server report, and mention the serving name when it differs from the weights.`;
}

export default function modelIdentity(pi: ExtensionAPI) {
	let cached: { key: string; text: string } | undefined;

	async function refresh(ctx: any) {
		const model = ctx.model;
		if (!model?.baseUrl) { cached = undefined; return; }
		const key = await ctx.modelRegistry.getApiKeyForProvider(model.provider).catch(() => undefined);
		const report = await askServer(model.baseUrl, model.id, key);
		if (!report.ok && report.why === "the server is not a local llama.cpp server") {
			cached = undefined;
			ctx.ui?.setStatus?.(STATUS_KEY, undefined);
			return;
		}
		cached = { key: model.provider + "/" + model.id, text: identityText(model.provider, model.id, report) };
		ctx.ui?.setStatus?.(STATUS_KEY, report.ok ? "serving " + report.weights : "serving: not reported");
	}

	pi.on("session_start", async (_event, ctx) => { await refresh(ctx); });
	pi.on("model_select", async (_event, ctx) => { await refresh(ctx); });
	pi.on("before_agent_start", async (event, ctx) => {
		const model = ctx.model;
		if (!model) return;
		if (!cached || cached.key !== model.provider + "/" + model.id) await refresh(ctx);
		if (!cached) return;
		return { systemPrompt: event.systemPrompt + cached.text };
	});
}
