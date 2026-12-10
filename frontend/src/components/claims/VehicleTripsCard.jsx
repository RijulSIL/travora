import { ArrowRight, Car, Plus, Trash2 } from 'lucide-react';

import { Card, LABEL, Note, fieldClass, inr } from './ClaimWizardShell';
import { VEHICLES, filledVehicleTrips, isByKm, newVehicleTrip, vehicleTripAmount, vehicleTripErrors, vehicleTripsTotal } from './vehicleTrips';

/** "₹8.50/km" */
const perKm = (rate) => (rate == null ? null : `${inr(rate)}/km`);

/**
 * Travel without a bill on a travel claim's bills step: a trip per row (from, to, how), paid km ×
 * the employee's per-km rate in their own car or on their two-wheeler, else the amount they paid in
 * cash for an auto, cab or public transport (see vehicleTrips.js). Open by default so it isn't missed.
 *
 * trips / onChange: the rows. rates: useVehicleRates(the trip's start date).
 * showErrors: after a try to move on with a row half filled in.
 */
export default function VehicleTripsCard({ id = 'own-vehicle', trips, onChange, rates, showErrors = false }) {
  const policy = rates?.rates;
  const change = (key, patch) => onChange(trips.map((trip) => (trip.key === key ? { ...trip, ...patch } : trip)));
  const remove = (key) => onChange(trips.filter((trip) => trip.key !== key));
  // A new trip starts on the last one's mode: trips are usually entered one kind after another.
  const add = () => {
    const last = trips[trips.length - 1];
    onChange([...trips, newVehicleTrip(last ? { vehicle_type: last.vehicle_type } : {})]);
  };
  const filled = filledVehicleTrips(trips);
  const total = vehicleTripsTotal(trips, rates.rateFor);
  const hasOwnVehicle = trips.some((trip) => isByKm(trip.vehicle_type));
  const hasCab = trips.some((trip) => trip.vehicle_type === 'CAB');
  const cabNeedsException = policy?.cab_needs_exception !== false;
  const rateText = [
    policy?.four_wheeler != null ? `own car ${perKm(policy.four_wheeler)}` : null,
    policy?.two_wheeler != null ? `two-wheeler ${perKm(policy.two_wheeler)}` : null,
  ]
    .filter(Boolean)
    .join(' · ');

  return (
    <div id={id} className="scroll-mt-24">
      <Card
        title="Travel without a bill"
        sub="Your own car or two-wheeler is paid by the km at your level's policy rate. For an auto, local taxi or public transport paid in cash, put in what you paid."
        action={
          trips.length ? (
            <button
              type="button"
              onClick={add}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-brand/30 bg-brand/5 px-2.5 text-xs font-bold text-brand hover:bg-brand/10"
            >
              <Plus size={14} /> Add a trip
            </button>
          ) : null
        }
      >
        {!trips.length ? (
          <button
            type="button"
            onClick={add}
            className="group flex w-full items-center gap-3.5 rounded-xl border-2 border-dashed border-brand/30 bg-brand/[0.03] px-4 py-4 text-left hover:border-brand/60 hover:bg-brand/[0.06]"
          >
            <span className="grid h-11 w-11 flex-none place-items-center rounded-full bg-white text-brand shadow-sm ring-1 ring-brand/20">
              <Car size={20} />
            </span>
            <span className="min-w-0 flex-1">
              <b className="block text-[13px] text-ink">Travelled somewhere you have no bill for?</b>
              <span className="mt-0.5 block text-xs text-slate-500">
                Your own car or two-wheeler{rateText ? ` (${rateText})` : ''}, or an auto, local taxi, bus or metro paid in cash.
              </span>
            </span>
            <span className="inline-flex h-8 flex-none items-center gap-1.5 rounded-lg bg-brand px-3 text-xs font-bold text-white group-hover:bg-brand/90">
              <Plus size={14} /> Add a trip
            </span>
          </button>
        ) : (
          <div className="space-y-2.5">
            {trips.map((trip, index) => {
              const errors = showErrors ? vehicleTripErrors(trip) : {};
              const byKm = isByKm(trip.vehicle_type);
              const rate = rates.rateFor(trip);
              const amount = vehicleTripAmount(trip, rate);
              const n = index + 1;
              const problem = errors.vehicle_type || errors.distance_km || errors.amount || '';
              let hint = '';
              if (byKm) {
                if (rate != null) hint = amount != null ? `${Number(trip.distance_km)} km × ${perKm(rate)}` : `${perKm(rate)} at your level`;
                else if (policy) hint = 'The policy has no rate for this vehicle at your level';
              }
              return (
                <div key={trip.key} className="rounded-xl border border-slate-200 bg-slate-50/40 px-3 py-3" aria-label={`Trip ${n} without a bill`} role="group">
                  <div className="mb-2 flex items-center justify-between gap-2">
                    <span className="text-[10.5px] font-extrabold uppercase tracking-[0.07em] text-slate-400">Trip {n}</span>
                    <button
                      type="button"
                      onClick={() => remove(trip.key)}
                      className="inline-flex h-7 items-center gap-1 rounded-lg px-2 text-[11.5px] font-bold text-slate-500 hover:bg-rose-50 hover:text-rose-700"
                      aria-label={`Remove trip ${n}`}
                    >
                      <Trash2 size={13} /> Remove
                    </button>
                  </div>
                  <div className="grid gap-x-2 gap-y-2.5 sm:grid-cols-[minmax(0,1fr)_16px_minmax(0,1fr)]">
                    <div className="min-w-0">
                      <label htmlFor={`${trip.key}-from`} className={LABEL}>
                        From
                      </label>
                      <input
                        id={`${trip.key}-from`}
                        className={fieldClass(errors.from_place)}
                        value={trip.from_place}
                        maxLength={255}
                        placeholder="e.g. Office, Sector 44, Gurugram"
                        onChange={(e) => change(trip.key, { from_place: e.target.value })}
                      />
                      {errors.from_place ? <p className="mt-1 text-[11.5px] font-bold text-rose-700">{errors.from_place}</p> : null}
                    </div>
                    <ArrowRight size={15} className="hidden self-center text-slate-400 sm:mt-5 sm:block" />
                    <div className="min-w-0">
                      <label htmlFor={`${trip.key}-to`} className={LABEL}>
                        To
                      </label>
                      <input
                        id={`${trip.key}-to`}
                        className={fieldClass(errors.to_place)}
                        value={trip.to_place}
                        maxLength={255}
                        placeholder="e.g. Client site, Noida"
                        onChange={(e) => change(trip.key, { to_place: e.target.value })}
                      />
                      {errors.to_place ? <p className="mt-1 text-[11.5px] font-bold text-rose-700">{errors.to_place}</p> : null}
                    </div>
                  </div>
                  <div className="mt-2.5 grid gap-x-3 gap-y-2.5 sm:grid-cols-[minmax(0,240px)_140px_minmax(0,1fr)] sm:items-start">
                    <div>
                      <label htmlFor={`${trip.key}-mode`} className={LABEL}>
                        How did you travel?
                      </label>
                      <select
                        id={`${trip.key}-mode`}
                        className={fieldClass(errors.vehicle_type)}
                        value={trip.vehicle_type}
                        onChange={(e) => change(trip.key, { vehicle_type: e.target.value })}
                      >
                        <option value="">Choose…</option>
                        {VEHICLES.map((vehicle) => (
                          <option key={vehicle.value} value={vehicle.value}>
                            {vehicle.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    {trip.vehicle_type ? (
                      byKm ? (
                        <div>
                          <label htmlFor={`${trip.key}-km`} className={LABEL}>
                            Distance
                          </label>
                          <div className="relative">
                            <input
                              id={`${trip.key}-km`}
                              inputMode="decimal"
                              className={`${fieldClass(errors.distance_km)} pr-9 font-mono tabular-nums`}
                              value={trip.distance_km}
                              placeholder="0"
                              onChange={(e) => change(trip.key, { distance_km: e.target.value.replace(/[^\d.]/g, '') })}
                            />
                            <span className="pointer-events-none absolute inset-y-0 right-2.5 flex items-center text-xs font-bold text-slate-400">km</span>
                          </div>
                        </div>
                      ) : (
                        <div>
                          <label htmlFor={`${trip.key}-amount`} className={LABEL}>
                            Amount paid
                          </label>
                          <div className="relative">
                            <span className="pointer-events-none absolute inset-y-0 left-2.5 flex items-center text-xs font-bold text-slate-400">₹</span>
                            <input
                              id={`${trip.key}-amount`}
                              inputMode="decimal"
                              className={`${fieldClass(errors.amount)} pl-6 font-mono tabular-nums`}
                              value={trip.amount}
                              placeholder="0"
                              onChange={(e) => change(trip.key, { amount: e.target.value.replace(/[^\d.]/g, '') })}
                            />
                          </div>
                        </div>
                      )
                    ) : (
                      <div className="hidden sm:block" />
                    )}
                    {/* A ride paid in cash shows its amount in the box above on a phone. */}
                    <div className={`sm:block sm:text-right ${trip.vehicle_type && !byKm ? 'hidden' : ''}`}>
                      <span className={LABEL}>Amount</span>
                      <div className="flex h-[38px] items-center font-mono text-[14px] font-bold tabular-nums text-ink sm:justify-end">
                        {amount != null ? inr(amount) : <span className="text-slate-300">—</span>}
                      </div>
                    </div>
                  </div>
                  {problem || hint || (trip.vehicle_type === 'CAB' && cabNeedsException) ? (
                    <div className="mt-1 flex flex-wrap justify-between gap-x-3 text-[11.5px]">
                      <span className="font-bold text-rose-700">{problem}</span>
                      {trip.vehicle_type === 'CAB' && cabNeedsException ? (
                        <span className="font-bold text-amber-700">No bill · needs an exception</span>
                      ) : (
                        <span className="text-slate-500">{hint}</span>
                      )}
                    </div>
                  ) : null}
                </div>
              );
            })}
            <div className="flex flex-wrap items-center justify-between gap-2.5 pt-0.5">
              <button type="button" onClick={add} className="inline-flex items-center gap-1.5 text-[12.5px] font-bold text-brand hover:underline">
                <Plus size={14} /> Add another trip
              </button>
              <span className="text-[12.5px] text-slate-500">
                {filled.length} trip{filled.length === 1 ? '' : 's'} · <b className="font-mono tabular-nums text-ink">{inr(total)}</b>
              </span>
            </div>
          </div>
        )}
        {hasCab && cabNeedsException ? (
          <Note tone="amber" title="The policy needs a bill for every taxi">
            Local taxi trips without one go as an exception: you&apos;ll give a reason when you submit. Booked on Uber, Ola or Rapido? Upload its
            receipt as a bill instead.
          </Note>
        ) : null}
        {hasOwnVehicle && policy?.allowed === false ? (
          <Note tone="amber" title="Own vehicle isn't one of your level's travel modes">
            These trips will need an exception when you submit.
          </Note>
        ) : null}
        {!trips.length || hasOwnVehicle ? (
          <p className="text-[11.5px] text-slate-500">The policy pays for own vehicle travel with your reporting manager&apos;s prior approval.</p>
        ) : null}
      </Card>
    </div>
  );
}
