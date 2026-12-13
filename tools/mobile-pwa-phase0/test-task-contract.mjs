import {readFileSync} from "node:fs";
import assert from "node:assert/strict";
import test from "node:test";
import {project, splitIdentity} from "./task-contract.mjs";

const fixtures = JSON.parse(readFileSync(new URL("./task-fixtures.json", import.meta.url)));
for (const fixture of fixtures) {
  test("desktop parity: " + fixture.name, () => {
    assert.deepEqual(project(fixture.path, fixture.markdown), fixture.expected);
  });
}
const id = "550e8400-e29b-41d4-a716-446655440000";
const annotation = ` <!-- sp:task:${id} -->`;
const opts = {identities: true};
test("marker does not affect task body or priority", () => {
  const task = project("/A", "- [ ] Repair @home" + annotation, opts)[0];
  assert.equal(task.id, id);
  assert.equal(task.priority, 0);
  assert.equal(task.text, "Repair");
});
test("stable ID after path, line, text and checkbox change", () => {
  assert.equal(project("/B", "\n- [x] Repair floor" + annotation, opts)[0].id,
               project("/A", "- [ ] Repair" + annotation, opts)[0].id);
});
test("nested UUID relationship", () => {
  const tasks = project("/A", "- [ ] Parent" + annotation + "\n  - [ ] Child", opts);
  assert.equal(tasks[1].parent, id);
});
test("duplicate ID within page fails closed", () => {
  assert.throws(() => project("/A", "- [ ] First" + annotation + "\n- [ ] Second" + annotation, opts), /duplicate/);
});
test("malformed, multiple and nonterminal markers fail closed", () => {
  for (const suffix of [" <!-- sp:task:invalid -->", annotation + annotation, annotation + " trailing"]) {
    assert.throws(() => splitIdentity("- [ ] Task" + suffix), /ambiguous/);
  }
});
test("non-task prose and unknown annotations not assigned identity", () => {
  assert.deepEqual(project("/A", "Prose" + annotation, opts), []);
  const line = "- [ ] Task <!-- other -->";
  assert.deepEqual(splitIdentity(line), {line, uuid: null});
});
