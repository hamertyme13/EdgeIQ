# Underdog Streaks

In Entry Builder, set the platform to Underdog and add two picks. Under
**Underdog Streaks**, choose a paper streak or a tracker for a streak
you have placed in Underdog. The draft is not placed as a regular entry.
For manual streaks, record the provider's actual result for each pick.
When prompted for a single pick, replace the draft with that next pick.

To import an already-started streak, put the two winning openers in the draft
first, followed by today's pick if you already made one. Select **Import an
active Underdog streak**, enter the original stake and opening date in
Eastern time, and confirm Underdog graded both openers as wins. The import
marks those wins as user reported and leaves the optional third pick pending.
Without a third pick, the tracker is ready for your next pick. Retrying the
same import does not create another streak.

- Tracked Underdog streaks target 11 correct picks. EdgeIQ records the
  stake and any cash-out amount you report; it never quotes, submits,
  or executes a cash-out. These records are separate from the paid ledger.
- Automatic research streaks target 10 hits and carry no simulated payout
  or bankroll impact. The scheduler maintains two slots, only when
  fresh, trackable standard offers are available. The default feed is
  Underdog. To practice when it is unavailable, set
  `EDGEIQ_PAPER_STREAK_PROVIDER=PrizePicks` in the desktop environment and
  relaunch. Each automatic pick retains its original provider; switching
  back affects only future picks and does not change any tracked streak.
- Openers use two picks; subsequent daily batches use one after both
  opening hits. A push or void does not count as a hit. A miss ends
  the streak. Paper scheduling uses Eastern dates and does not replace
  a finished streak again on the same date.
- Automatic outcomes come from verified player finals for the frozen line and matchup.
  If there is no match, the pick stays pending. Regular player-prop
  availability is not proof an offer is eligible for Underdog's Streaks lobby.

Official reference: [Underdog Streaks rules](https://help.underdogsports.com/en/articles/9612436-streaks-rules)
and [base multipliers](https://help.underdogsports.com/en/articles/11007684-streaks-base-multipliers).
