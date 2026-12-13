// Resolves the "typebox" and "@earendil-works/pi-ai" imports of index.ts to the test stub. In pi, both are provided by the host.
export async function resolve(specifier, context, next) {
	if (specifier === "typebox" || specifier === "@earendil-works/pi-ai") {
		return { url: new URL("./typebox-stub.mjs", import.meta.url).href, shortCircuit: true, format: "module" };
	}
	return next(specifier, context);
}
