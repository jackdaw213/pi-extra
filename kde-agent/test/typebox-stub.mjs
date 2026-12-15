// Test stand-in for pi's typebox builder: enough for index.ts to build the tool schema.
// Object marks every property required unless it is wrapped in Optional, as typebox does.
const schema = (type) => (options = {}) => ({ type, ...options });
export const Type = {
	Object: (properties, options = {}) => ({
		type: "object",
		properties,
		required: Object.keys(properties).filter((key) => !properties[key].optional),
		...options,
	}),
	String: schema("string"),
	Boolean: schema("boolean"),
	Number: schema("number"),
	Array: (items, options = {}) => ({ type: "array", items, ...options }),
	Optional: (inner) => ({ ...inner, optional: true }),
};
// pi-ai's StringEnum: a plain string enum schema (screenshot.ts).
export const StringEnum = (values, options = {}) => ({ type: "string", enum: [...values], ...options });
