// FOMOD ModuleConfig.xml: text decoding, a small tolerant XML reader, the FOMOD model and the default selection.

export interface FomodFile {
  source: string; // "/"-separated, relative to the archive root
  destination: string; // "/"-separated, relative to the FOMOD base dir
  isFolder: boolean;
  priority: number;
}

/** Dependency tree. `file` (fileDependency) is never met; `game` (gameDependency) is always met. */
export type FomodCondition =
  | { type: "flag"; flag: string; value: string }
  | { type: "file" }
  | { type: "game" }
  | { type: "compound"; operator: "And" | "Or"; items: FomodCondition[] };

export interface FomodPlugin {
  name: string;
  type: string; // Required | Recommended | Optional | NotUsable (default type when a dependencyType is used)
  files: FomodFile[];
  flags: { name: string; value: string }[];
}

export interface FomodGroup {
  name: string;
  type: string; // SelectExactlyOne | SelectAtLeastOne | SelectAtMostOne | SelectAny | SelectAll
  plugins: FomodPlugin[];
}

export interface FomodStep {
  name: string;
  visible: FomodCondition; // always met when the step has no <visible>
  groups: FomodGroup[];
}

export interface FomodConfig {
  requiredFiles: FomodFile[];
  steps: FomodStep[];
  conditionalFiles: { condition: FomodCondition; files: FomodFile[] }[];
}

/** Bytes of an XML file to text. UTF-16LE with a BOM (FF FE) or UTF-8 with a BOM (EF BB BF) are handled. */
export function decodeXml(buf: Buffer): string {
  if (buf[0] === 0xff && buf[1] === 0xfe) return buf.subarray(2).toString("utf16le");
  return buf.toString("utf8").replace(/^\uFEFF/, "");
}

interface XmlElement {
  name: string;
  attrs: Record<string, string>;
  text: string;
  children: XmlElement[];
}

const ENTITIES = new Map([
  ["amp", "&"],
  ["lt", "<"],
  ["gt", ">"],
  ["quot", '"'],
  ["apos", "'"],
]);

function decodeEntities(s: string): string {
  return s.replace(/&(#x[0-9a-fA-F]+|#\d+|\w+);/g, (whole, e: string) => {
    if (e[0] !== "#") return ENTITIES.get(e) ?? whole;
    const code = e[1] === "x" ? Number.parseInt(e.slice(2), 16) : Number.parseInt(e.slice(1), 10);
    return String.fromCodePoint(code);
  });
}

function skipPast(src: string, marker: string, from: number): number {
  const end = src.indexOf(marker, from);
  return end < 0 ? src.length : end + marker.length;
}

// Index of the ">" that closes the tag starting at `from`, ignoring ">" inside quoted attribute values.
function tagEnd(src: string, from: number): number {
  let quote = "";
  for (let i = from; i < src.length; i++) {
    const c = src[i];
    if (quote) {
      if (c === quote) quote = "";
    } else if (c === '"' || c === "'") {
      quote = c;
    } else if (c === ">") {
      return i;
    }
  }
  return src.length;
}

/** Returns a pseudo root whose children are the top-level elements. Comments, declarations and DOCTYPEs are skipped. */
function parseXml(src: string): XmlElement {
  const doc: XmlElement = { name: "", attrs: {}, text: "", children: [] };
  const stack = [doc];
  const top = () => stack[stack.length - 1];
  let i = 0;
  while (i < src.length) {
    const lt = src.indexOf("<", i);
    const stop = lt < 0 ? src.length : lt;
    if (stop > i) top().text += decodeEntities(src.slice(i, stop));
    if (lt < 0) break;
    if (src.startsWith("<!--", lt)) {
      i = skipPast(src, "-->", lt);
    } else if (src.startsWith("<![CDATA[", lt)) {
      const close = src.indexOf("]]>", lt);
      const end = close < 0 ? src.length : close;
      top().text += src.slice(lt + 9, end);
      i = Math.min(src.length, end + 3);
    } else if (src[lt + 1] === "?" || src[lt + 1] === "!") {
      i = skipPast(src, ">", lt);
    } else {
      const gt = tagEnd(src, lt);
      const body = src.slice(lt + 1, gt);
      i = gt + 1;
      if (body.startsWith("/")) {
        const open = stack.findLastIndex((el) => el.name === body.slice(1).trim());
        if (open > 0) stack.length = open;
      } else {
        const selfClosing = body.endsWith("/");
        const inner = selfClosing ? body.slice(0, -1) : body;
        const attrs: Record<string, string> = {};
        for (const m of inner.matchAll(/([^\s=]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g)) {
          attrs[m[1]] = decodeEntities(m[2] ?? m[3]);
        }
        const el: XmlElement = { name: inner.trim().split(/\s/)[0], attrs, text: "", children: [] };
        top().children.push(el);
        if (!selfClosing) stack.push(el);
      }
    }
  }
  return doc;
}

function kids(el: XmlElement | undefined, name: string): XmlElement[] {
  return (el?.children ?? []).filter((c) => c.name === name);
}

function kid(el: XmlElement | undefined, name: string): XmlElement | undefined {
  return kids(el, name)[0];
}

const slash = (path: string): string => path.replace(/\\/g, "/");

function fileEntries(el: XmlElement | undefined): FomodFile[] {
  return (el?.children ?? [])
    .filter((c) => c.name === "file" || c.name === "folder")
    .map((c) => {
      const isFolder = c.name === "folder";
      const source = slash(c.attrs.source ?? "");
      return {
        source,
        destination: slash(c.attrs.destination ?? (isFolder ? "" : source)),
        isFolder,
        priority: Number.parseInt(c.attrs.priority ?? "0", 10) || 0,
      };
    });
}

// Children of a <dependencies>, <visible> or pattern element. No element means "always met".
function parseCondition(el: XmlElement | undefined): FomodCondition {
  const items: FomodCondition[] = [];
  for (const c of el?.children ?? []) {
    if (c.name === "flagDependency") {
      items.push({ type: "flag", flag: c.attrs.flag ?? "", value: c.attrs.value ?? "" });
    } else if (c.name === "fileDependency") {
      items.push({ type: "file" });
    } else if (c.name === "gameDependency") {
      items.push({ type: "game" });
    } else if (c.name === "dependencies") {
      items.push(parseCondition(c));
    }
  }
  return { type: "compound", operator: el?.attrs.operator === "Or" ? "Or" : "And", items };
}

function pluginType(el: XmlElement): string {
  const desc = kid(el, "typeDescriptor");
  const type = kid(desc, "type") ?? kid(kid(desc, "dependencyType"), "defaultType");
  return type?.attrs.name ?? "Optional";
}

function parsePlugin(el: XmlElement): FomodPlugin {
  return {
    name: el.attrs.name ?? "",
    type: pluginType(el),
    files: fileEntries(kid(el, "files")),
    flags: kids(kid(el, "conditionFlags"), "flag").map((f) => ({
      name: f.attrs.name ?? "",
      value: f.text.trim(),
    })),
  };
}

function parseGroup(el: XmlElement): FomodGroup {
  return {
    name: el.attrs.name ?? "",
    type: el.attrs.type ?? "SelectAny",
    plugins: kids(kid(el, "plugins"), "plugin").map(parsePlugin),
  };
}

function parseStep(el: XmlElement): FomodStep {
  return {
    name: el.attrs.name ?? "",
    visible: parseCondition(kid(el, "visible")),
    groups: kids(kid(el, "optionalFileGroups"), "group").map(parseGroup),
  };
}

export function parseFomod(xml: string): FomodConfig {
  const config = kid(parseXml(xml), "config");
  if (!config) throw new Error("not a FOMOD ModuleConfig.xml: no <config> element");
  const patterns = kids(kid(kid(config, "conditionalFileInstalls"), "patterns"), "pattern");
  return {
    requiredFiles: fileEntries(kid(config, "requiredInstallFiles")),
    steps: kids(kid(config, "installSteps"), "installStep").map(parseStep),
    conditionalFiles: patterns.map((p) => ({
      condition: parseCondition(kid(p, "dependencies")),
      files: fileEntries(kid(p, "files")),
    })),
  };
}

// Plugins a group selects by default.
function pickPlugins(group: FomodGroup): FomodPlugin[] {
  if (group.type === "SelectAll") return group.plugins.filter((p) => p.type !== "NotUsable");
  let picked = group.plugins.filter((p) => p.type === "Required" || p.type === "Recommended");
  if (picked.length === 0 && (group.type === "SelectExactlyOne" || group.type === "SelectAtLeastOne")) {
    const first = group.plugins.find((p) => p.type !== "NotUsable");
    picked = first ? [first] : [];
  }
  if (group.type === "SelectExactlyOne") picked = picked.slice(0, 1);
  return picked;
}

function evalCondition(c: FomodCondition, flags: Map<string, string>): boolean {
  switch (c.type) {
    case "flag":
      return flags.get(c.flag) === c.value;
    case "file":
      return false;
    case "game":
      return true;
    case "compound": {
      const results = c.items.map((i) => evalCondition(i, flags));
      return c.operator === "Or" ? results.some(Boolean) : results.every(Boolean);
    }
  }
}

/** Options and files for the default choices: Required/Recommended plugins, first usable plugin when a group needs one. */
export function defaultSelection(cfg: FomodConfig): { options: string[]; files: FomodFile[] } {
  const flags = new Map<string, string>();
  const options: string[] = [];
  const files: FomodFile[] = [...cfg.requiredFiles];
  for (const step of cfg.steps) {
    if (!evalCondition(step.visible, flags)) continue;
    for (const group of step.groups) {
      for (const plugin of pickPlugins(group)) {
        options.push(`${group.name}: ${plugin.name}`);
        files.push(...plugin.files);
        for (const f of plugin.flags) flags.set(f.name, f.value);
      }
    }
  }
  for (const pattern of cfg.conditionalFiles) {
    if (evalCondition(pattern.condition, flags)) files.push(...pattern.files);
  }
  return { options, files };
}
