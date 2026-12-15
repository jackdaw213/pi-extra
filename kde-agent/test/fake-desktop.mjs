// Fake of the computer-use-linux REPL `desktop` object, for the window
// allow-list tests (desktop-script.test.mjs, section 3). It follows the real
// API's shape, read from the REPL source in the computer-use-linux binary:
//   - window handles, element handles and the top-level input functions all
//     end in api.call(tool, args), the one RPC function of the REPL;
//   - `cua` is the same object as `desktop`.
// The guard wraps api.call. Every call that gets past the guard reaches `server`
// below, which records it in `rpcs`. Nothing here sends input to a desktop.
//
// Options (fakeDesktop(windows, options)):
//   nodes        accessibility nodes per window title (default: NODES)
//   focusable    false: activate_window never changes the focus
//   refuseFocus  window ids that activate_window does not focus (a stale duplicate window). A function
//                (windowId, state) => boolean decides per call (a modal dialog refuses its parent).
//   size         {width, height} of a window capture (default 1200 x 800)
//   deviceScale  image pixels per capture pixel (default 1; 2 for a HiDPI screen)
//   app          an app model: nodes(win, state) gives the tree of a window, and
//                onInput({tool, args, state, windows, element}) handles input tools.
//                It may change `windows` and `state.focused`. It returns the reply.
//   snapshotCache  true: the REPL's one snapshot cache. Every get_app_state replaces the
//                latest snapshot, and an element action whose snapshot_id is not the latest
//                is refused with the REPL's own "not the cached snapshot" error.
//   atSpiRoute   false: no AT-SPI background route (type_text on an element, press_key Enter or space on one).
//   penRoute     false: no pen route (click, scroll, drag at a point of a window, delivery background).
//
// Focus, as the server does it: a screenshot of a window raises it (raise_window defaults to true; false is
// refused unless the window is focused). A click with no delivery at a point of a window, or on an element
// that is not a plain left click with an AT-SPI action (click, press or toggle as its first action), is a
// pointer click: it raises the window. A raised window is listed in state.raises. focusable false stops both.
//
// Background delivery (`delivery: "background"`), as the computer-use-linux server answers it:
//   - a route that exists delivers the input. The AT-SPI routes leave the focus where it is. The pen
//     route gives the target window the focus, as a tap does (state.focused). The reply has
//     background {requested, used: true, route}.
//   - no route: the first such call of the session sends nothing and answers the notice
//     {ok: false, background: {requested, used: false, delivered: false, reason, retry_to_continue: true}}.
//     Every later no-route call sends the input with focus (background {requested, used: false}),
//     and it is recorded in state.blindSends.
// Element keys with a route: Enter, Return and space. Window keys (no element) have no route (one seat on KWin).
// Screenshots with screenshot_file_path write a file (mode 0600, never replacing one),
// as the computer-use-linux server does. The bytes are a stand-in, not an image.

import { writeFileSync, existsSync } from "node:fs";
import { extname, isAbsolute } from "node:path";

export const KCALC = { window_id: 6017230868999237, title: "KCalc", app_id: "org.kde.kcalc", wm_class: "org.kde.kcalc" };
export const ZEN = { window_id: 3518511013205108, title: "Zen Browser", app_id: "zen", wm_class: "zen" };
export const KONSOLE = { window_id: 4732136258403296, title: "pi-extra : systemd-run — Konsole", app_id: "org.kde.konsole", wm_class: "org.kde.konsole" };

/** Accessibility nodes per window title, as get_app_state would return them. */
const NODES = {
	KCalc: [
		{ index: 0, role: "push button", name: "Two" },
		{ index: 1, role: "push button", name: "Equals" },
		{ index: 2, role: "label", name: "6" },
	],
	"Zen Browser": [
		{ index: 0, role: "push button", name: "Close tab" },
		{ index: 1, role: "entry", name: "Search" },
	],
};

const ELEMENT_KEY_ROUTE = /^(Return|Enter|space| )$/i;

/** True when the server sends this click through the element's AT-SPI action (a plain left click, first action click, press or toggle). */
function atSpiClick(args, node) {
	const plain = (args.button === undefined || args.button === "left") && (args.click_count === undefined || args.click_count === 1);
	const first = Array.isArray(node?.actions) ? node.actions[0] : undefined;
	const name = typeof first === "object" && first !== null ? first.name : first;
	return plain && ["click", "press", "toggle"].includes(String(name ?? "").toLowerCase());
}

/** The route a background call has here ("at-spi", "kwin-pen") or null. */
function backgroundRoute(tool, args, options = {}) {
	const element = args.element_index !== undefined;
	if (tool === "type_text" && element) return options.atSpiRoute === false ? null : "at-spi";
	if (tool === "press_key" && element) return options.atSpiRoute !== false && ELEMENT_KEY_ROUTE.test(String(args.key)) ? "at-spi" : null;
	if (["click", "scroll", "drag"].includes(tool) && !element && args.window_id !== undefined && (args.x !== undefined || args.start_x !== undefined)) {
		return options.penRoute === false ? null : "kwin-pen";
	}
	return null;
}

/** The reason the notice gives for a call with no route. */
function noRouteReason(tool, args) {
	if (args.element_index !== undefined) return `${tool} on this element has no background route`;
	if (tool === "click" || tool === "scroll" || tool === "drag") return "no pen route for this pointer input (KWin 6.3 or later is needed)";
	return "KWin has one seat: no background route for keys to a window";
}

export function normalizeHotkey(keyOrChord) {
	if (Array.isArray(keyOrChord)) return keyOrChord.map((part) => String(part).trim()).filter(Boolean).join("+");
	return String(keyOrChord);
}

function matchesWindow(win, query) {
	if (typeof query === "number") return win.window_id === query;
	if (typeof query === "function") return Boolean(query(win));
	if (typeof query === "string") {
		const q = query.toLowerCase();
		return [win.title, win.app_id, win.wm_class].some((v) => String(v || "").toLowerCase().includes(q));
	}
	return false;
}

function matchesNode(node, matcher) {
	if (typeof matcher === "function") return Boolean(matcher(node));
	if (!matcher || typeof matcher !== "object") return false;
	if (matcher.role !== undefined && !String(node.role).toLowerCase().includes(String(matcher.role).toLowerCase())) return false;
	if (matcher.exactRole !== undefined && node.role !== matcher.exactRole) return false;
	if (matcher.name !== undefined && !String(node.name || "").toLowerCase().includes(String(matcher.name).toLowerCase())) return false;
	if (matcher.exactName !== undefined && node.name !== matcher.exactName) return false;
	return true;
}

/** The argument shape the REPL's click functions build from (target, y) or (opts). */
function clickParams(targetOrX = {}, yOrOpts, maybeOpts) {
	if (typeof targetOrX === "number" && typeof yOrOpts === "number") return { ...(maybeOpts || {}), x: targetOrX, y: yOrOpts };
	if (typeof targetOrX === "string") return { ...(yOrOpts && typeof yOrOpts === "object" ? yOrOpts : {}), name: targetOrX };
	if (targetOrX && typeof targetOrX === "object") return { ...targetOrX, ...(yOrOpts && typeof yOrOpts === "object" ? yOrOpts : {}) };
	return {};
}

function elementHandle(api, node, windowId, snapshotId) {
	const wid = windowId ?? null;
	const el = {
		...node,
		_node: node,
		_windowId: wid,
		_snapshotId: snapshotId,
		click: async (opts = {}) => api.click({ ...(wid != null ? { window_id: wid } : {}), ...opts, element_index: node.index, snapshot_id: snapshotId }),
		doubleClick: async (opts = {}) => api.click({ ...(wid != null ? { window_id: wid } : {}), ...opts, element_index: node.index, click_count: 2, snapshot_id: snapshotId }),
		rightClick: async (opts = {}) => api.click({ ...(wid != null ? { window_id: wid } : {}), ...opts, element_index: node.index, button: "right", snapshot_id: snapshotId }),
		performAction: async (action, opts = {}) => api.performAction({ ...(wid != null ? { window_id: wid } : {}), ...opts, element_index: node.index, ...(action ? { action } : {}), snapshot_id: snapshotId }),
		setValue: async (value, opts = {}) => api.setValue({ ...(wid != null ? { window_id: wid } : {}), ...opts, element_index: node.index, value: String(value), snapshot_id: snapshotId }),
		type: async (text, opts = {}) => api.typeText({ ...(wid != null ? { window_id: wid } : {}), ...opts, element_index: node.index, text: String(text), snapshot_id: snapshotId }),
		press: async (key, opts = {}) => api.pressKey({ ...(wid != null ? { window_id: wid } : {}), ...opts, element_index: node.index, key: normalizeHotkey(key), snapshot_id: snapshotId }),
		toJSON: () => node,
	};
	return el;
}

function windowHandle(api, win) {
	const wid = win.window_id;
	const h = {
		...win,
		id: wid,
		window_id: wid,
		focus: async (opts = {}) => api.call("activate_window", { ...opts, window_id: wid }),
		activate: async (opts = {}) => h.focus(opts),
		move: async (x, y, opts = {}) => api.call("move_window", { ...opts, window_id: wid, x, y }),
		resize: async (width, height, opts = {}) => api.call("resize_window", { ...opts, window_id: wid, width, height }),
		state: async (opts = {}) => api.getAppState({ ...opts, window_id: wid }),
		summary: async (opts = {}) => (await h.state(opts)).accessibility_tree.map((n) => `[${n.index}] ${n.role} ${n.name}`),
		find: async (matcher, opts = {}) => {
			const st = await h.state(opts);
			const node = st.accessibility_tree.find((n) => matchesNode(n, matcher));
			return node ? elementHandle(api, node, wid, st.snapshot_id) : null;
		},
		findAll: async (matcher, opts = {}) => {
			const st = await h.state(opts);
			return st.accessibility_tree.filter((n) => matchesNode(n, matcher)).map((n) => elementHandle(api, n, wid, st.snapshot_id));
		},
		waitFor: async (matcher, opts = {}) => {
			const st = await h.state({ interactive_only: opts.interactive_only ?? true });
			const node = st.accessibility_tree.find((n) => matchesNode(n, matcher));
			if (node) return elementHandle(api, node, wid, st.snapshot_id);
			throw new Error(`waitFor element timed out after ${opts.timeoutMs ?? 5000}ms`);
		},
		click: async (t, y, m) => api.click({ ...clickParams(t, y, m), window_id: wid, ...(typeof t === "number" ? { relative: true } : {}) }),
		doubleClick: async (t, y, m) => api.click({ ...clickParams(t, y, m), window_id: wid, click_count: 2 }),
		rightClick: async (t, y, m) => api.click({ ...clickParams(t, y, m), window_id: wid, button: "right" }),
		clickAll: async (targets, opts = {}) => api.clickAll(targets, { ...opts, window_id: wid }),
		fillForm: async (fields, opts = {}) => api.fillForm(fields, { ...opts, window_id: wid }),
		type: async (text, opts = {}) => api.typeText(text, { ...opts, window_id: wid }),
		key: async (k, opts = {}) => api.pressKey(normalizeHotkey(k), { ...opts, window_id: wid }),
		press: async (k, opts = {}) => h.key(k, opts),
		hotkey: async (keys, opts = {}) => h.key(keys, opts),
		scroll: async (dirOrOpts, pages) => api.call("scroll", typeof dirOrOpts === "string" ? { direction: dirOrOpts, pages, window_id: wid } : { ...dirOrOpts, window_id: wid }),
		drag: async (x1, y1, x2, y2, opts = {}) => api.call("drag", { ...opts, window_id: wid, start_x: x1, start_y: y1, end_x: x2, end_y: y2 }),
		screenshot: async (opts = {}) => api.call("screenshot", { format: "jpeg", quality: 75, ...opts, window_id: wid }),
		toJSON: () => win,
	};
	return h;
}

/**
 * A fake desktop. `windows` are the open windows; `state.focused` is the index of
 * the focused one (null for none). `rpcs` lists every call that reached the server.
 */
export function fakeDesktop(windows = [KCALC, ZEN], options = {}) {
	const state = { focused: options.focused === undefined ? 0 : options.focused, nodes: options.nodes ?? NODES, captures: [], lastTree: {}, latestTree: [], reads: 0, latestSnapshot: null, refusals: [], noticed: false, blindSends: [], raises: [] };
	const rpcs = [];
	const deliverInput = async (tool, args) => {
		if (options.app?.onInput && INPUT_TOOLS.has(tool)) {
			const element = (a) => (state.lastTree[a.window_id] ?? [])[a.element_index];
			const reply = await options.app.onInput({ tool, args, state, windows, element });
			return reply ?? { ok: true, tool };
		}
		return { ok: true, tool };
	};
	const listing = (w) => ({
		window_id: w.window_id,
		title: w.title,
		app_id: w.app_id,
		wm_class: w.wm_class,
		pid: w.pid ?? 4242,
		focused: false,
		hidden: false,
		backend: "kwin",
		client_type: "wayland",
		...(w.bounds ? { bounds: w.bounds } : {}),
	});
	const server = async (tool, args) => {
		if (options.snapshotCache && ELEMENT_INPUT.has(tool) && args.element_index !== undefined && args.snapshot_id !== undefined && args.snapshot_id !== state.latestSnapshot) {
			state.refusals.push({ tool, snapshot_id: args.snapshot_id });
			throw new Error(`${tool} was not sent: snapshot_id "${args.snapshot_id}" is not the cached snapshot: a later get_app_state, include_tree or perform_action recovery replaced it, and its element indices could name other elements now. Call get_app_state and use the element_index values and snapshot_id it returns.`);
		}
		switch (tool) {
			case "list_windows":
				return { windows: windows.map(listing) };
			case "focused_window": {
				const w = state.focused === null ? undefined : windows[state.focused];
				return { focused_window: w ? listing(w) : null };
			}
			case "activate_window": {
				// Focus moves to the window, unless the fake is told focus cannot be taken.
				const i = windows.findIndex((x) => x.window_id === args.window_id);
				const refused = typeof options.refuseFocus === "function" ? Boolean(options.refuseFocus(args.window_id, state)) : (options.refuseFocus ?? []).includes(args.window_id);
				if (i >= 0 && options.focusable !== false && !refused) state.focused = i;
				return { ok: true, tool };
			}
			case "get_app_state": {
				const w = windows.find((x) => x.window_id === args.window_id);
				const tree = !w ? [] : options.app?.nodes ? options.app.nodes(w, state) : state.nodes[w.title] ?? [];
				if (w) state.lastTree[w.window_id] = tree;
				state.latestTree = tree;
				state.reads += 1;
				const snapshot_id = `snap-${w?.window_id ?? "desktop"}-${state.reads}`;
				state.latestSnapshot = snapshot_id;
				const inline = args.max_tree_bytes === 0 ? [] : tree;
				return { snapshot_id, window_context: { window_id: w?.window_id ?? null }, accessibility_tree: inline };
			}
			case "get_tree_page":
				return { nodes: state.latestTree, next_offset: null };
			case "screenshot": {
				const w = windows.find((x) => x.window_id === args.window_id) ?? windows[state.focused] ?? null;
				const target = windows.findIndex((x) => x.window_id === args.window_id);
				if (target >= 0 && args.raise_window === false && state.focused !== target) throw new Error("raise_window=false requires the requested window to already be focused");
				if (target >= 0 && args.raise_window !== false && options.focusable !== false && state.focused !== target) {
					state.focused = target;
					state.raises.push(args.window_id);
				}
				const scale = args.scale ?? 1;
				const size = options.size ?? { width: 1200, height: 800 };
				const coordinateWidth = Math.round(size.width * scale);
				const coordinateHeight = Math.round(size.height * scale);
				const dev = options.deviceScale ?? 1;
				const format = args.format ?? "png";
				const bytes = Buffer.from(`fake-${state.captures.length + 1}-${format}`);
				const meta = {
					format,
					quality: args.quality ?? null,
					scale,
					width: Math.round(coordinateWidth * dev),
					height: Math.round(coordinateHeight * dev),
					coordinate_width: coordinateWidth,
					coordinate_height: coordinateHeight,
					bytes: bytes.length,
					cropped_to_window: args.window_id !== undefined,
					window_title: w?.title ?? null,
				};
				if (args.screenshot_file_path !== undefined) {
					const path = args.screenshot_file_path;
					const wantExt = format === "jpeg" ? [".jpg", ".jpeg"] : [".png"];
					if (!isAbsolute(path)) throw new Error("screenshot_file_path must be absolute");
					if (!wantExt.includes(extname(path).toLowerCase())) throw new Error("the extension must match the format");
					if (existsSync(path)) throw new Error("screenshot_file_path exists: a file is never replaced");
					writeFileSync(path, bytes, { flag: "wx", mode: 0o600 });
					meta.file_path = path;
				}
				state.captures.push({ args: { ...args }, meta });
				return meta;
			}
			default: {
				const background = args.delivery === "background";
				const route = background ? backgroundRoute(tool, args, options) : null;
				if (background && !route) {
					if (!state.noticed) {
						state.noticed = true;
						return { ok: false, tool, background: { requested: true, used: false, delivered: false, reason: noRouteReason(tool, args), retry_to_continue: true }, message: `${tool}: no background route; normal input would move the keyboard focus and pointer` };
					}
					state.blindSends.push({ tool, args: { ...args } });
				}
				if (route === "kwin-pen") {
					const i = windows.findIndex((x) => x.window_id === args.window_id);
					if (i >= 0) state.focused = i;
				}
				if (tool === "click" && !background && args.window_id !== undefined) {
					const node = args.element_index === undefined ? null : (state.lastTree[args.window_id] ?? []).find((n) => n.index === args.element_index);
					if (args.element_index === undefined || !atSpiClick(args, node)) {
						const i = windows.findIndex((x) => x.window_id === args.window_id);
						if (i >= 0 && options.focusable !== false && state.focused !== i) {
							state.focused = i;
							state.raises.push(args.window_id);
						}
					}
				}
				const reply = await deliverInput(tool, args);
				if (!background) return reply;
				return { ...reply, background: route ? { requested: true, used: true, route } : { requested: true, used: false } };
			}
		}
	};
	const api = {
		async call(tool, args = {}) {
			rpcs.push({ tool, args });
			return server(tool, args);
		},
		async getAppState(opts = {}) {
			return api.call("get_app_state", { include_screenshot: false, interactive_only: true, ...opts });
		},
		async listWindows() {
			return api.call("list_windows", {});
		},
		async windows() {
			const res = await api.listWindows();
			return res.windows.map((w) => windowHandle(api, w));
		},
		async focusedWindow() {
			return api.call("focused_window", {});
		},
		async focused() {
			const res = await api.focusedWindow();
			return res.focused_window ? windowHandle(api, res.focused_window) : null;
		},
		async window(query) {
			const found = (await api.windows()).find((w) => matchesWindow(w, query));
			if (!found) throw new Error(`No matching window found for ${JSON.stringify(query)}`);
			return found;
		},
		async app(query) {
			return api.window(query);
		},
		async getWindow(query) {
			return api.window(query);
		},
		async screenshot(opts = {}) {
			return api.call("screenshot", opts);
		},
		find: (st, matcher) => {
			const node = st.accessibility_tree.find((n) => matchesNode(n, matcher));
			return node ? elementHandle(api, node, st.window_context?.window_id ?? null, st.snapshot_id) : null;
		},
		// Top-level input. Each one ends in api.call, as in the REPL.
		async click(targetOrX, yOrOpts, maybeOpts) {
			return api.call("click", clickParams(targetOrX, yOrOpts, maybeOpts));
		},
		async doubleClick(targetOrX, yOrOpts, maybeOpts) {
			return api.call("click", { ...clickParams(targetOrX, yOrOpts, maybeOpts), click_count: 2 });
		},
		async rightClick(targetOrX, yOrOpts, maybeOpts) {
			return api.call("click", { ...clickParams(targetOrX, yOrOpts, maybeOpts), button: "right" });
		},
		async middleClick(targetOrX, yOrOpts, maybeOpts) {
			return api.call("click", { ...clickParams(targetOrX, yOrOpts, maybeOpts), button: "middle" });
		},
		async performAction(opts = {}) {
			return api.call("perform_action", { ...opts });
		},
		async setValue(opts = {}) {
			return api.call("set_value", { ...opts, value: String(opts.value) });
		},
		async scroll(opts = {}) {
			return api.call("scroll", { ...opts });
		},
		async drag(opts = {}) {
			return api.call("drag", { ...opts });
		},
		async typeText(textOrOpts, extra = {}) {
			return api.call("type_text", typeof textOrOpts === "string" ? { ...extra, text: textOrOpts } : { ...textOrOpts });
		},
		async type(text, extra) {
			return api.typeText(text, extra);
		},
		async pressKey(keyOrOpts, extra = {}) {
			return api.call("press_key", typeof keyOrOpts === "string" || Array.isArray(keyOrOpts) ? { ...extra, key: normalizeHotkey(keyOrOpts) } : { ...keyOrOpts });
		},
		async key(key, extra) {
			return api.pressKey(key, extra);
		},
		async press(key, extra) {
			return api.pressKey(key, extra);
		},
		async hotkey(keys, extra) {
			return api.pressKey(normalizeHotkey(keys), extra);
		},
		async clickAll(targets, opts = {}) {
			const results = [];
			for (const t of targets) results.push(await api.click(typeof t === "number" ? { ...opts, element_index: t } : { ...opts, ...clickParams(t) }));
			return { ok: true, results };
		},
		async fillForm(fields, opts = {}) {
			const results = [];
			for (const f of fields) {
				if (f.mode === "type") {
					await api.click({ ...opts, ...f });
					results.push(await api.typeText(f.value, opts.window_id !== undefined ? { window_id: opts.window_id } : {}));
				} else {
					results.push(await api.setValue({ ...opts, ...f }));
				}
			}
			return { ok: true, results };
		},
		sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
		help: () => "Desktop JS REPL API (`desktop` / alias `cua`, persistent bindings, top-level await, sleep(ms), viewImage(shot)):",
	};
	return { desktop: api, rpcs, state, windows };
}

/** The input tools: the ones the allow-list must stop. */
export const INPUT_TOOLS = new Set(["click", "type_text", "press_key", "perform_action", "set_value", "scroll", "drag", "activate_window", "move_window", "resize_window"]);
/** The input tools that take an element index (and so a snapshot). */
const ELEMENT_INPUT = new Set(["click", "type_text", "press_key", "perform_action", "set_value"]);

/** Input calls the server received after index `from` of the rpc log. */
export function inputsSince(rpcs, from = 0) {
	return rpcs.slice(from).filter((r) => INPUT_TOOLS.has(r.tool));
}
