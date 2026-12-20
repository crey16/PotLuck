// The group page's link to its tournaments — reserved slot, filled by
// issue #13. Mounted in GroupShell.tsx by the foundation issue (#2) so #13
// only edits this file. Hidden until built: it renders nothing.

export type TournamentsLinkProps = {
  groupId: string;
};

export function TournamentsLink(props: TournamentsLinkProps): null {
  void props;
  return null;
}
