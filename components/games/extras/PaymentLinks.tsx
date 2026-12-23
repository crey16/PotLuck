// Payment links on the settle-up list — reserved slot, filled by issue #11.
// Mounted in SettleUp.tsx by the foundation issue (#2) so #11 only edits
// this file. Renders nothing until then.

import type { SettlementRecord } from "@/lib/games/types";

export type PaymentLinksProps = {
  sessionId: string;
  settlements: SettlementRecord[];
  playerNames: Map<string, string>;
};

export function PaymentLinks(props: PaymentLinksProps): null {
  void props;
  return null;
}
