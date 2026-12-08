// pi entry point: the mods extension. All logic lives in lib/extension.ts (testable without pi).
import { Type } from "typebox";
import { StringEnum } from "@earendil-works/pi-ai";
import { createExtension } from "./lib/extension.ts";

export default createExtension({ Type, StringEnum });
