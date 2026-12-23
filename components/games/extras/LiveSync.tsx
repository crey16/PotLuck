// Live realtime sync for a session — reserved slot, filled by issue #15.
// Mounted in SessionShell.tsx by the foundation issue (#2) so #15 only
// edits this file. Renders nothing until then.

export type LiveSyncProps = {
  groupId: string;
  sessionId: string;
  /** Called when a remote change means the session should reload. */
  onRemoteChange: () => Promise<void>;
};

export function LiveSync(props: LiveSyncProps): null {
  void props;
  return null;
}
