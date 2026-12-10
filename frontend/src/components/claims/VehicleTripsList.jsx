import { Bike, Bus, Car, CarTaxiFront } from 'lucide-react';

import { inr } from './ClaimWizardShell';
import { isByKm, vehicleLabel } from './vehicleTrips';

const ICONS = { FOUR_WHEELER: Car, TWO_WHEELER: Bike, AUTO: CarTaxiFront, CAB: CarTaxiFront, PUBLIC_TRANSPORT: Bus };

/** 12.50 → "12.5" */
const km = (value) => String(Number(value));

/**
 * A claim's trips without a bill as saved (claim.vehicle_trips): route, how, km × the rate (own
 * vehicle) or "paid in cash", and the amount — for the employee before submitting, and for
 * approvers and Finance. Nothing when the claim has none.
 */
export default function VehicleTripsList({ trips, headingClass = 'mb-1 text-xs font-bold text-slate-500' }) {
  if (!trips?.length) return null;
  const total = trips.reduce((sum, trip) => sum + Number(trip.amount || 0), 0);
  return (
    <div>
      <div className={headingClass}>Travel without a bill ({trips.length})</div>
      <div className="divide-y divide-slate-100 border-y border-slate-100">
        {trips.map((trip) => {
          const Icon = ICONS[trip.vehicle_type] || Car;
          const how =
            isByKm(trip.vehicle_type) && trip.distance_km != null
              ? `${km(trip.distance_km)} km × ${inr(trip.rate_per_km)}/km`
              : 'paid in cash, no bill';
          return (
            <div key={trip.id} className="flex items-start justify-between gap-2.5 py-1.5 text-[12.5px]">
              <span className="flex min-w-0 items-start gap-2 text-slate-700">
                <Icon size={13} className="mt-0.5 shrink-0 text-slate-400" />
                <span className="min-w-0 break-words">
                  {trip.from_place} → {trip.to_place}
                  <span className="block text-[11.5px] text-slate-500">
                    {vehicleLabel(trip.vehicle_type)} · {how}
                  </span>
                </span>
              </span>
              <b className="shrink-0 font-mono tabular-nums text-ink">{inr(trip.amount)}</b>
            </div>
          );
        })}
        {trips.length > 1 ? (
          <div className="flex justify-between gap-2.5 py-1.5 text-[12.5px] font-bold text-ink">
            <span>Total</span>
            <span className="font-mono tabular-nums">{inr(total)}</span>
          </div>
        ) : null}
      </div>
    </div>
  );
}
