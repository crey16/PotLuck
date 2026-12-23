// The group page's link to its tournaments (#13). Mounted under the heading
// in GroupShell.tsx, which only renders once RLS has shown the caller the
// group — so only active members ever see it.

import Link from "next/link";

export type TournamentsLinkProps = {
  groupId: string;
};

export function TournamentsLink({ groupId }: TournamentsLinkProps) {
  return (
    <Link href={`/games/${groupId}/tournaments`} className="blueprint tourn-link">
      <span>
        <strong>Tournaments</strong>
        <span className="text-dim tourn-link-sub"> · results kept apart from the cash board</span>
      </span>
      <span aria-hidden="true">→</span>
    </Link>
  );
}
