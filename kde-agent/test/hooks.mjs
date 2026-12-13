// Resolves the "typebox" import of index.ts to the test stub. In pi, typebox is provided by the host.
export async function resolve(specifier, context, next) {
	if (specifier === "typebox") {
		return { url: new URL("./typebox-stub.mjs", import.meta.url).href, shortCircuit: true, format: "module" };
	}
	return next(specifier, context);
}
