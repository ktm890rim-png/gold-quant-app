/** Permanent boundary for this browser deployment. No env flag or UI can enable
 * remote trading, a broker session or an MT5 call. Return type intentionally
 * stays void so callers can retain legacy parsing code without unreachable-code
 * type narrowing; the implementation always refuses. */
export function refuseRemoteTrading(): void {
  throw new Error('Browser PAPER / DRY_RUN only: gateway and remote execution disabled');
}
