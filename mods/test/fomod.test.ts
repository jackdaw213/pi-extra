import { test } from "node:test";
import assert from "node:assert/strict";
import { decodeXml, defaultSelection, parseFomod } from "../lib/fomod.ts";

// A ModuleConfig.xml as mod authors write it: comments, CDATA, entities, backslash paths.
const MODULE_CONFIG = String.raw`<?xml version="1.0" encoding="utf-8"?>
<config xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="http://qconsulting.ca/fo3/ModConfig5.0.xsd">
  <moduleName>Texture Pack &amp; Extras</moduleName>
  <!-- required files come first -->
  <requiredInstallFiles>
    <folder source="Data\Core" destination="" priority="0" />
    <file source="README.txt" destination="readme.txt" priority="0" />
  </requiredInstallFiles>
  <installSteps order="Explicit">
    <installStep name="Resolution and extras">
      <optionalFileGroups order="Explicit">
        <group name="Resolution" type="SelectExactlyOne">
          <plugins order="Explicit">
            <plugin name="1080p Textures">
              <description>Smaller downloads</description>
              <files>
                <folder source="Textures\1080p" destination="" priority="0" />
              </files>
              <conditionFlags>
                <flag name="RES">1080p</flag>
              </conditionFlags>
              <typeDescriptor><type name="Optional" /></typeDescriptor>
            </plugin>
            <plugin name="4K Textures">
              <description><![CDATA[Best <quality> & detail]]></description>
              <files>
                <folder source="Textures\4K" priority="0" />
              </files>
              <conditionFlags>
                <flag name="RES">4K</flag>
              </conditionFlags>
              <typeDescriptor><type name="Recommended" /></typeDescriptor>
            </plugin>
          </plugins>
        </group>
        <group name="Extras" type="SelectAny">
          <plugins order="Explicit">
            <plugin name="Music">
              <files><file source="Extras\music.bsa" destination="music.bsa" priority="0" /></files>
              <typeDescriptor><type name="Optional" /></typeDescriptor>
            </plugin>
            <plugin name="Hi-res &amp; Icons">
              <files><file source="Extras\icons.bsa" destination="icons.bsa" priority="1" /></files>
              <conditionFlags><flag name="ICONS">on</flag></conditionFlags>
              <typeDescriptor><type name="Recommended" /></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
    <installStep name="Experimental">
      <visible>
        <dependencies operator="And">
          <flagDependency flag="EXPERIMENTAL" value="on" />
        </dependencies>
      </visible>
      <optionalFileGroups>
        <group name="Beta" type="SelectExactlyOne">
          <plugins>
            <plugin name="Beta build">
              <files><file source="Beta\beta.esp" /></files>
              <typeDescriptor><type name="Recommended" /></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
  </installSteps>
  <conditionalFileInstalls>
    <patterns>
      <pattern>
        <dependencies operator="And">
          <flagDependency flag="RES" value="4K" />
          <flagDependency flag="ICONS" value="on" />
        </dependencies>
        <files>
          <file source="Compat\4K fix.esp" />
        </files>
      </pattern>
      <pattern>
        <dependencies operator="And">
          <flagDependency flag="RES" value="1080p" />
          <flagDependency flag="ICONS" value="on" />
        </dependencies>
        <files>
          <file source="Compat\1080p fix.esp" />
        </files>
      </pattern>
    </patterns>
  </conditionalFileInstalls>
</config>
`;

const EXPECTED_SELECTION = {
  options: ["Resolution: 4K Textures", "Extras: Hi-res & Icons"],
  files: [
    { source: "Data/Core", destination: "", isFolder: true, priority: 0 },
    { source: "README.txt", destination: "readme.txt", isFolder: false, priority: 0 },
    { source: "Textures/4K", destination: "", isFolder: true, priority: 0 },
    { source: "Extras/icons.bsa", destination: "icons.bsa", isFolder: false, priority: 1 },
    { source: "Compat/4K fix.esp", destination: "Compat/4K fix.esp", isFolder: false, priority: 0 },
  ],
};

test("default selection of a realistic ModuleConfig.xml", () => {
  const cfg = parseFomod(MODULE_CONFIG);

  assert.deepEqual(defaultSelection(cfg), EXPECTED_SELECTION);
});

test("the parsed model keeps groups, plugins, flags and step visibility", () => {
  const cfg = parseFomod(MODULE_CONFIG);

  assert.deepEqual(
    cfg.steps.map((s) => s.name),
    ["Resolution and extras", "Experimental"],
  );
  const [resolution, extras] = cfg.steps[0].groups;
  assert.equal(resolution.type, "SelectExactlyOne");
  assert.deepEqual(
    resolution.plugins.map((p) => [p.name, p.type, p.flags]),
    [
      ["1080p Textures", "Optional", [{ name: "RES", value: "1080p" }]],
      ["4K Textures", "Recommended", [{ name: "RES", value: "4K" }]],
    ],
  );
  assert.equal(extras.plugins[1].name, "Hi-res & Icons");
  assert.deepEqual(cfg.steps[1].visible, {
    type: "compound",
    operator: "And",
    items: [{ type: "compound", operator: "And", items: [{ type: "flag", flag: "EXPERIMENTAL", value: "on" }] }],
  });
});

test("a UTF-16LE file with a BOM gives the same config and selection as UTF-8", () => {
  const utf16 = Buffer.from("\uFEFF" + MODULE_CONFIG, "utf16le");

  assert.equal(utf16[0], 0xff);
  assert.equal(utf16[1], 0xfe);
  assert.equal(decodeXml(utf16), MODULE_CONFIG);
  assert.deepEqual(parseFomod(decodeXml(utf16)), parseFomod(MODULE_CONFIG));
  assert.deepEqual(defaultSelection(parseFomod(decodeXml(utf16))), EXPECTED_SELECTION);
});

test("decodeXml strips a UTF-8 BOM and leaves plain UTF-8 alone", () => {
  const withBom = Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), Buffer.from(MODULE_CONFIG, "utf8")]);

  assert.equal(decodeXml(withBom), MODULE_CONFIG);
  assert.equal(decodeXml(Buffer.from("<config/>", "utf8")), "<config/>");
});

test("a SelectExactlyOne group with no Recommended plugin picks the first usable one", () => {
  const cfg = parseFomod(`<config><installSteps><installStep name="S"><optionalFileGroups>
    <group name="Body" type="SelectExactlyOne"><plugins>
      <plugin name="Unusable"><typeDescriptor><type name="NotUsable"/></typeDescriptor><files><file source="a.esp"/></files></plugin>
      <plugin name="Optional A"><files><file source="b.esp"/></files></plugin>
      <plugin name="Optional B"><typeDescriptor><type name="Optional"/></typeDescriptor><files><file source="c.esp"/></files></plugin>
    </plugins></group>
    <group name="Only unusable" type="SelectAtLeastOne"><plugins>
      <plugin name="Nope"><typeDescriptor><type name="NotUsable"/></typeDescriptor><files><file source="d.esp"/></files></plugin>
    </plugins></group>
  </optionalFileGroups></installStep></installSteps></config>`);

  assert.deepEqual(defaultSelection(cfg), {
    options: ["Body: Optional A"],
    files: [{ source: "b.esp", destination: "b.esp", isFolder: false, priority: 0 }],
  });
});

test("SelectExactlyOne keeps only the first Recommended plugin", () => {
  const cfg = parseFomod(`<config><installSteps><installStep name="S"><optionalFileGroups>
    <group name="Pick one" type="SelectExactlyOne"><plugins>
      <plugin name="First"><typeDescriptor><type name="Recommended"/></typeDescriptor><files><file source="1.esp"/></files></plugin>
      <plugin name="Second"><typeDescriptor><type name="Recommended"/></typeDescriptor><files><file source="2.esp"/></files></plugin>
    </plugins></group>
  </optionalFileGroups></installStep></installSteps></config>`);

  assert.deepEqual(defaultSelection(cfg).options, ["Pick one: First"]);
});

test("SelectAny picks only Required and Recommended plugins; SelectAll picks every usable one", () => {
  const cfg = parseFomod(`<config><installSteps><installStep name="S"><optionalFileGroups>
    <group name="Any" type="SelectAny"><plugins>
      <plugin name="Opt"><files><file source="o.esp"/></files></plugin>
      <plugin name="Req"><typeDescriptor><type name="Required"/></typeDescriptor><files><file source="r.esp"/></files></plugin>
    </plugins></group>
    <group name="All" type="SelectAll"><plugins>
      <plugin name="X"><files><file source="x.esp"/></files></plugin>
      <plugin name="Gone"><typeDescriptor><type name="NotUsable"/></typeDescriptor><files><file source="g.esp"/></files></plugin>
      <plugin name="Y"><typeDescriptor><type name="Recommended"/></typeDescriptor><files><file source="y.esp"/></files></plugin>
    </plugins></group>
  </optionalFileGroups></installStep></installSteps></config>`);

  assert.deepEqual(defaultSelection(cfg).options, ["Any: Req", "All: X", "All: Y"]);
});

test("a step's visible condition sees flags set by earlier steps", () => {
  const cfg = parseFomod(`<config><installSteps>
    <installStep name="Mode"><optionalFileGroups><group name="Mode" type="SelectExactlyOne"><plugins>
      <plugin name="Advanced"><conditionFlags><flag name="MODE">advanced</flag></conditionFlags>
        <typeDescriptor><type name="Recommended"/></typeDescriptor><files><file source="adv.ini"/></files></plugin>
    </plugins></group></optionalFileGroups></installStep>
    <installStep name="Advanced options"><visible><dependencies operator="And">
        <flagDependency flag="MODE" value="advanced"/></dependencies></visible>
      <optionalFileGroups><group name="Tweaks" type="SelectAny"><plugins>
        <plugin name="Sharp"><typeDescriptor><type name="Recommended"/></typeDescriptor><files><file source="sharp.ini"/></files></plugin>
      </plugins></group></optionalFileGroups></installStep>
  </installSteps></config>`);

  assert.deepEqual(defaultSelection(cfg).options, ["Mode: Advanced", "Tweaks: Sharp"]);
});

test("visible honours Or with gameDependency (met) and And with fileDependency (not met)", () => {
  const cfg = parseFomod(`<config><installSteps>
    <installStep name="Or step"><visible><dependencies operator="Or">
        <fileDependency file="never.esp" state="Active"/><gameDependency version="1.0"/></dependencies></visible>
      <optionalFileGroups><group name="A" type="SelectAny"><plugins>
        <plugin name="A1"><typeDescriptor><type name="Recommended"/></typeDescriptor><files><file source="a.esp"/></files></plugin>
      </plugins></group></optionalFileGroups></installStep>
    <installStep name="And step"><visible><dependencies operator="And">
        <fileDependency file="never.esp" state="Active"/><gameDependency version="1.0"/></dependencies></visible>
      <optionalFileGroups><group name="B" type="SelectAny"><plugins>
        <plugin name="B1"><typeDescriptor><type name="Recommended"/></typeDescriptor><files><file source="b.esp"/></files></plugin>
      </plugins></group></optionalFileGroups></installStep>
  </installSteps></config>`);

  assert.deepEqual(defaultSelection(cfg).options, ["A: A1"]);
});

test("a plugin's default dependencyType is used as its type", () => {
  const cfg = parseFomod(`<config><installSteps><installStep name="S"><optionalFileGroups>
    <group name="G" type="SelectAny"><plugins>
      <plugin name="P"><typeDescriptor><dependencyType><defaultType name="Recommended"/><patterns/></dependencyType></typeDescriptor>
        <files><file source="p.esp"/></files></plugin>
    </plugins></group>
  </optionalFileGroups></installStep></installSteps></config>`);

  assert.deepEqual(defaultSelection(cfg).options, ["G: P"]);
});

test("file and folder destinations default to the source (file) or root (folder); XML entities decode", () => {
  const cfg = parseFomod(String.raw`<config>
    <requiredInstallFiles>
      <file source="Core\a &amp; b.txt" />
      <folder source="Data\Textures" />
      <file source="x.txt" destination="sub\y.txt" priority="-2" />
    </requiredInstallFiles>
  </config>`);

  assert.deepEqual(defaultSelection(cfg).files, [
    { source: "Core/a & b.txt", destination: "Core/a & b.txt", isFolder: false, priority: 0 },
    { source: "Data/Textures", destination: "", isFolder: true, priority: 0 },
    { source: "x.txt", destination: "sub/y.txt", isFolder: false, priority: -2 },
  ]);
});

test("parseFomod rejects a file without a config element", () => {
  assert.throws(() => parseFomod("<foo><bar/></foo>"), /not a FOMOD ModuleConfig\.xml/);
});
