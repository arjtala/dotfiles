import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

// jstest and other terminal UIs can produce a single enormous CR-delimited line.
// Apply this at request time so it also covers results in resumed sessions.
export default function studioBashOutput(pi: ExtensionAPI) {
	pi.on("context", (event, ctx) => {
		if (ctx.model?.provider !== "studio" || ctx.model.contextWindow > 32768) return;
		const messages = event.messages.map(message => {
			if (message.role !== "toolResult" || message.toolName !== "bash") return message;
			const content = message.content.map(block => {
				if (block.type !== "text" || Buffer.byteLength(block.text) <= 8192) return block;
				const bytes = Buffer.from(block.text);
				const head = bytes.subarray(0, 3072).toString("utf8");
				const tail = bytes.subarray(-3072).toString("utf8");
				return { ...block, text: head + "\n[Shell output shortened for context. " +
					(bytes.length - 6144) + " bytes omitted. Use a filtered query for further detail.]\n" + tail };
			});
			return { ...message, content };
		});
		return { messages };
	});
}
