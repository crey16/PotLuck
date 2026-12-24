import { TournamentShell } from "@/components/games/tournaments/TournamentShell";

export const metadata = { title: "Tournament — PotLuck" };

export default async function TournamentPage({
  params,
}: {
  params: Promise<{ groupId: string; tournamentId: string }>;
}) {
  const { groupId, tournamentId } = await params;
  return (
    <main className="page page-narrow" style={{ paddingTop: "var(--space-8)" }}>
      <TournamentShell groupId={groupId} tournamentId={tournamentId} />
    </main>
  );
}
