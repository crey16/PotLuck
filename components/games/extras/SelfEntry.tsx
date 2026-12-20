// Player self-entry on a session — reserved slot, filled by issue #14.
// Mounted in SessionShell.tsx by the foundation issue (#2) so #14 only
// edits this file. Renders nothing until then.

export type SelfEntryProps = {
  groupId: string;
  sessionId: string;
  /** Called after a write so the session reloads from the source of truth. */
  onChanged: () => Promise<void>;
};

export function SelfEntry(props: SelfEntryProps): null {
  void props;
  return null;
}
