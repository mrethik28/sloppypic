/**
 * The edit list. Code changes the poster freely, then `commit` turns what changed into one
 * reversible edit. A MutationObserver records the changes, so no feature can forget to.
 */
type Step =
  | { kind: "value"; node: Node; attribute: string | null; namespace: string | null; before: string | null; after: string | null }
  | { kind: "tree"; parent: Node; added: Node[]; removed: Node[]; next: Node | null };

export interface Edit {
  label: string;
  steps: Step[];
  selectedBefore: Element[];
  selectedAfter: Element[];
}

export class History {
  private readonly observer: MutationObserver;
  private records: MutationRecord[] = [];
  private edits: Edit[] = [];
  private position = 0;
  private saved: Edit | null = null;
  private sealed: Edit | null = null;

  constructor(root: Node) {
    this.observer = new MutationObserver((records) => this.records.push(...records));
    this.observer.observe(root, {
      attributes: true,
      attributeOldValue: true,
      characterData: true,
      characterDataOldValue: true,
      childList: true,
      subtree: true,
    });
  }

  get canUndo(): boolean { return this.position > 0; }
  get canRedo(): boolean { return this.position < this.edits.length; }
  get dirty(): boolean { return this.current !== this.saved; }
  get current(): Edit | null { return this.edits[this.position - 1] ?? null; }
  /** Later changes may not join the edit that is being saved. */
  seal(): void { this.sealed = this.current; }
  markSaved(edit: Edit | null): void { this.saved = edit; }

  /** Turn everything that changed since the last commit into one edit, or add it to `into`. */
  commit(label: string, selectedBefore: Element[], selectedAfter: Element[], into: Edit | null = null): boolean {
    const steps = this.takeSteps();
    if (!steps.length) return false;
    if (into && into === this.current && into !== this.sealed && !this.canRedo) {
      into.steps.push(...steps);
      into.selectedAfter = selectedAfter;
      return true;
    }
    this.edits.length = this.position;
    this.edits.push({ label, steps, selectedBefore, selectedAfter });
    this.position += 1;
    return true;
  }

  /** Put back everything that changed since the last commit. */
  revert(): void {
    const steps = this.takeSteps();
    this.apply(steps, false);
  }

  undo(): Edit | null {
    const edit = this.current;
    if (!edit) return null;
    this.apply(edit.steps, false);
    this.position -= 1;
    return edit;
  }

  redo(): Edit | null {
    const edit = this.edits[this.position];
    if (!edit) return null;
    this.apply(edit.steps, true);
    this.position += 1;
    return edit;
  }

  private takeSteps(): Step[] {
    const records = this.records.concat(this.observer.takeRecords());
    this.records = [];
    const steps: Step[] = [];
    const seen = new Map<Node, Set<string>>();
    for (const record of records) {
      if (record.type === "childList") {
        steps.push({
          kind: "tree",
          parent: record.target,
          added: [...record.addedNodes],
          removed: [...record.removedNodes],
          next: record.nextSibling,
        });
        continue;
      }
      // A drag writes the same value many times. Only the first and the last one matter.
      const key = record.type === "attributes" ? `${record.attributeNamespace ?? ""} ${record.attributeName}` : "";
      let keys = seen.get(record.target);
      if (!keys) seen.set(record.target, (keys = new Set()));
      if (keys.has(key)) continue;
      keys.add(key);
      const after = record.type === "attributes"
        ? (record.target as Element).getAttributeNS(record.attributeNamespace, record.attributeName!)
        : (record.target as CharacterData).data;
      if (after === record.oldValue) continue;
      steps.push({
        kind: "value",
        node: record.target,
        attribute: record.attributeName,
        namespace: record.attributeNamespace,
        before: record.oldValue,
        after,
      });
    }
    return steps;
  }

  private apply(steps: Step[], forward: boolean): void {
    for (const step of forward ? steps : steps.toReversed()) {
      if (step.kind === "value") {
        const value = forward ? step.after : step.before;
        if (step.attribute === null) (step.node as CharacterData).data = value ?? "";
        else if (value === null) (step.node as Element).removeAttributeNS(step.namespace, step.attribute);
        else {
          // setAttributeNS would drop the prefix of names such as xlink:href.
          const element = step.node as Element;
          const existing = element.getAttributeNodeNS(step.namespace, step.attribute);
          if (existing) existing.value = value;
          else element.setAttributeNS(step.namespace, PREFIXES[step.namespace ?? ""] + step.attribute, value);
        }
      } else {
        for (const node of forward ? step.removed : step.added) step.parent.removeChild(node);
        for (const node of forward ? step.added : step.removed) step.parent.insertBefore(node, step.next);
      }
    }
    this.records = [];
    this.observer.takeRecords();
  }
}

const PREFIXES: Record<string, string> = {
  "": "",
  "http://www.w3.org/1999/xlink": "xlink:",
  "http://www.w3.org/XML/1998/namespace": "xml:",
};
