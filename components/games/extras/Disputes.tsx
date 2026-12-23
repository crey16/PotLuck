// Ledger disputes on a session — reserved slot, filled by issue #12.
// Mounted in SessionShell.tsx by the foundation issue (#2) so #12 only
// edits this file. Renders nothing until then.

export type DisputesProps = {
  groupId: string;
  sessionId: string;
  /** Called after a write so the session reloads from the source of truth. */
  onChanged: () => Promise<void>;
};

export function Disputes(props: DisputesProps): null {
  void props;
  return null;
}
