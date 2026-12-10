// Trips without a bill on a travel claim: from, to and how. In the employee's own car or on their
// two-wheeler it's paid km × their per-km rate in the policy in effect when the trip started; an
// auto, cab or public transport paid in cash, the amount they type in. The server works the amounts
// out again when the claim is saved (reimbursement_service._save_vehicle_trips); the ones here are
// a preview. A cab without a bill needs an exception (CAB_WITHOUT_BILL).
import { useEffect, useState } from 'react';

import { reimbursementApi } from '../../services/reimbursementApi';
import { todayIst } from '../../utils/formatters';

// `byKm`: paid by the km (own vehicle), else the amount paid.
export const VEHICLES = [
  { value: 'FOUR_WHEELER', label: 'Own car (four-wheeler)', short: 'Own car', byKm: true },
  { value: 'TWO_WHEELER', label: 'Own two-wheeler', short: 'Own two-wheeler', byKm: true },
  { value: 'AUTO', label: 'Auto', short: 'Auto' },
  { value: 'CAB', label: 'Local Taxi', short: 'Local Taxi' },
  { value: 'PUBLIC_TRANSPORT', label: 'Public transport (bus, metro)', short: 'Public transport' },
];
const vehicleOf = (value) => VEHICLES.find((v) => v.value === value);
export const vehicleLabel = (value) => vehicleOf(value)?.short || value;
export const isByKm = (value) => Boolean(vehicleOf(value)?.byKm);
const RATE_KEY = { FOUR_WHEELER: 'four_wheeler', TWO_WHEELER: 'two_wheeler' };
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;
const MAX_KM = 5000;
const MAX_AMOUNT = 1000000;

let counter = 0;

/** A trip row as the form holds it (`key` only tells rows apart on screen). No mode until picked. */
export function newVehicleTrip(values = {}) {
  counter += 1;
  return { key: `vt-${counter}`, from_place: '', to_place: '', vehicle_type: '', distance_km: '', amount: '', ...values };
}

/** The rows for a saved claim's vehicle_trips. */
export function vehicleTripsFromClaim(rows) {
  return (rows || []).map((trip) =>
    newVehicleTrip({
      from_place: trip.from_place || '',
      to_place: trip.to_place || '',
      vehicle_type: trip.vehicle_type || '',
      distance_km: isByKm(trip.vehicle_type) && trip.distance_km != null ? String(Number(trip.distance_km)) : '',
      amount: !isByKm(trip.vehicle_type) && trip.amount != null ? String(Number(trip.amount)) : '',
    }),
  );
}

/** A row nothing has been typed into yet: left out when the claim is saved. */
const isBlank = (trip) =>
  !trip.from_place.trim() && !trip.to_place.trim() && !String(trip.distance_km).trim() && !String(trip.amount).trim();

/** What the claim is saved with (ClaimDraftIn.vehicle_trips): km for an own vehicle, else the amount. */
export function vehicleTripsPayload(trips) {
  return trips
    .filter((trip) => !isBlank(trip))
    .map((trip) => {
      const byKm = isByKm(trip.vehicle_type);
      return {
        from_place: trip.from_place.trim(),
        to_place: trip.to_place.trim(),
        vehicle_type: trip.vehicle_type,
        distance_km: byKm ? String(trip.distance_km).trim() || null : null,
        amount: byKm ? null : String(trip.amount).trim() || null,
      };
    });
}

export const filledVehicleTrips = (trips) => trips.filter((trip) => !isBlank(trip));

/** A positive number up to `max`, or what's wrong with it. */
function numberError(raw, { missing, max, tooMuch }) {
  const text = String(raw).trim();
  const value = Number(text);
  if (!text) return missing;
  if (!Number.isFinite(value) || value <= 0) return 'More than 0';
  if (value > max) return tooMuch;
  return '';
}

/** What's wrong with one row, by field ({ from_place, to_place, vehicle_type, distance_km, amount });
 * {} when fine. Matches the server's checks. */
export function vehicleTripErrors(trip) {
  if (isBlank(trip)) return {};
  const errors = {};
  if (!trip.from_place.trim()) errors.from_place = 'Where from?';
  if (!trip.to_place.trim()) errors.to_place = 'Where to?';
  if (!vehicleOf(trip.vehicle_type)) errors.vehicle_type = 'Pick how you travelled';
  else if (isByKm(trip.vehicle_type)) {
    const problem = numberError(trip.distance_km, { missing: 'Fill in the km', max: MAX_KM, tooMuch: `At most ${MAX_KM.toLocaleString('en-IN')} km a trip` });
    if (problem) errors.distance_km = problem;
  } else {
    const problem = numberError(trip.amount, { missing: 'Fill in the amount you paid', max: MAX_AMOUNT, tooMuch: 'That amount is too large' });
    if (problem) errors.amount = problem;
  }
  return errors;
}

/** The first problem across the rows, as "Trip without a bill 2: fill in the km"; '' when none. */
export function vehicleTripsProblem(trips) {
  const filled = filledVehicleTrips(trips);
  for (let i = 0; i < filled.length; i += 1) {
    const errors = Object.values(vehicleTripErrors(filled[i]));
    if (errors.length) {
      const label = filled.length > 1 ? `Trip without a bill ${i + 1}` : 'Trip without a bill';
      return `${label}: ${errors[0].charAt(0).toLowerCase()}${errors[0].slice(1)}`;
    }
  }
  return '';
}

/**
 * The employee's per-km rates (GET /claims/vehicle-rates) in the policy in effect on `day` — the
 * trip's start date (today until it's known). Returns { rateFor(trip), rates: the reply or null }.
 */
export function useVehicleRates(day) {
  const on = ISO_DAY.test(day || '') ? day : todayIst();
  const [byDate, setByDate] = useState({});

  useEffect(() => {
    if (byDate[on]) return undefined;
    let live = true;
    reimbursementApi
      .vehicleRates(on)
      .then((res) => {
        if (live) setByDate((prev) => ({ ...prev, [on]: res.data }));
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [on, byDate]);

  const rates = byDate[on] || null;
  const rateFor = (trip) => {
    const rate = rates?.[RATE_KEY[trip.vehicle_type]];
    return rate == null ? null : Number(rate);
  };
  return { rateFor, rates };
}

/** The row's amount: km × rate for an own vehicle, else what was paid (null until known). */
export function vehicleTripAmount(trip, rate) {
  if (!vehicleOf(trip.vehicle_type)) return null;
  if (!isByKm(trip.vehicle_type)) {
    const paid = Number(String(trip.amount).trim());
    return String(trip.amount).trim() && Number.isFinite(paid) && paid > 0 ? Math.round(paid * 100) / 100 : null;
  }
  const km = Number(String(trip.distance_km).trim());
  if (rate == null || !String(trip.distance_km).trim() || !Number.isFinite(km) || km <= 0) return null;
  return Math.round(km * rate * 100) / 100;
}

/** The rows' total at the rates known so far. */
export function vehicleTripsTotal(trips, rateFor) {
  return filledVehicleTrips(trips).reduce((sum, trip) => sum + (vehicleTripAmount(trip, rateFor(trip)) || 0), 0);
}
