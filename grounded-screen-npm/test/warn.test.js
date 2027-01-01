import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { CHECK_NOT_RUN, withWarnings } from "../src/proxy.js";

const object = { object: { name: "Ada" }, grounded: { name: true } };

describe("extract warn", () => {
  it("leaves the reply unchanged when warn is left out or false", () => {
    assert.equal(withWarnings("extract_preview", { text: "a" }, object), object);
    assert.equal(withWarnings("grounded_extract", { text: "a", warn: false }, object), object);
    assert.equal(withWarnings("screen_preview", { warn: true }, object), object);
  });

  it("passes a list or the service phrase through", () => {
    const listed = { ...object, warnings: [{ text: "noted", start: 0, end: 1, fields: [] }] };
    const empty = { ...object, warnings: [] };
    const phrase = { ...object, warnings: CHECK_NOT_RUN };
    assert.equal(withWarnings("extract_preview", { warn: true }, listed), listed);
    assert.equal(withWarnings("grounded_extract", { warn: true }, empty), empty);
    assert.equal(withWarnings("extract_preview", { warn: true }, phrase), phrase);
    assert.notEqual(phrase.warnings, []);
  });

  it("shows a check that did not run, not an empty list", () => {
    const out = withWarnings("extract_preview", { warn: true }, object);
    assert.equal(out.warnings, CHECK_NOT_RUN);
    assert.deepEqual(out.object, object.object);
    assert.equal(withWarnings("grounded_extract", { warn: true }, { extracted: false, error: "x" }).warnings, undefined);
  });
});
