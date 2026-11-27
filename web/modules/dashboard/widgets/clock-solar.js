import {clockParts} from './clock-format.js';

const DAY = 86_400_000;
const J2000 = Date.UTC(2000, 0, 1, 12);
const RAD = Math.PI / 180;
// The upper limb crosses the level horizon when the Sun's centre is 50 arcminutes below it.
const HORIZON = Math.sin(-50 / 60 * RAD);
const days = new Map();

// US Naval Observatory, https://aa.usno.navy.mil/faq/sun_approx and /faq/GAST.
// UTC is adequate here: the calculated events are displayed to the nearest minute.
function heightAboveHorizon(time, latitude, longitude) {
  const d = (time - J2000) / DAY;
  const anomaly = (357.529 + 0.98560028 * d) * RAD;
  const ecliptic = (280.459 + 0.98564736 * d + 1.915 * Math.sin(anomaly) + 0.020 * Math.sin(2 * anomaly)) * RAD;
  const obliquity = (23.439 - 0.00000036 * d) * RAD;
  const rightAscension = Math.atan2(Math.cos(obliquity) * Math.sin(ecliptic), Math.cos(ecliptic));
  const declination = Math.asin(Math.sin(obliquity) * Math.sin(ecliptic));
  const hourAngle = ((18.697375 + 24.065709824279 * d) * 15 + longitude) * RAD - rightAscension;
  return Math.sin(latitude * RAD) * Math.sin(declination)
    + Math.cos(latitude * RAD) * Math.cos(declination) * Math.cos(hourAngle) - HORIZON;
}

function localDay(time, timezone) {
  const {year, month, day} = clockParts(new Date(time), timezone);
  return Date.UTC(year, month - 1, day);
}

// Locate each maximum or minimum before looking for a change of sign. Checking
// only on a fixed time grid would miss a brief sunrise close to the polar circle.
function extremum(height, centre, maximum) {
  let start = centre - DAY / 4, end = centre + DAY / 4;
  while (end - start > 1000) {
    const step = (end - start) / 3;
    const a = start + step, b = end - step;
    if ((height(a) < height(b)) === maximum) start = a;
    else end = b;
  }
  return (start + end) / 2;
}

function crossing(height, start, end, rising) {
  while (end - start > 500) {
    const mid = (start + end) / 2;
    if ((height(mid) >= 0) === rising) end = mid;
    else start = mid;
  }
  return Math.round((start + end) / 2);
}

function calculateDay(date, city) {
  const {latitude, longitude, timezone} = city;
  const height = time => heightAboveHorizon(time, latitude, longitude);
  const noon = date + DAY * (0.5 - longitude / 360);
  let sunrise = null, sunset = null;
  const events = [];
  // Adjacent solar days provide the bounds of the visible arc on either side
  // of civil midnight, including zones on the opposite side of the date line.
  let previous = extremum(height, noon - 2 * DAY, true);
  let above = height(previous) >= 0;
  for (let halfDay = -3; halfDay <= 4; halfDay++) {
    const next = extremum(height, noon + halfDay * DAY / 2, halfDay % 2 === 0);
    const nextAbove = height(next) >= 0;
    if (above !== nextAbove) {
      const time = crossing(height, previous, next, nextAbove);
      events.push({time, rising: nextAbove});
      if (localDay(time, timezone) === date) {
        if (nextAbove) sunrise ??= time;
        else sunset ??= time;
      }
    }
    previous = next;
    above = nextAbove;
  }
  return {sunrise, sunset, events};
}

/** Local-date events as UTC instants; progress follows the current daylight or night interval. */
export function solarDay(now, city) {
  const result = {sunrise: null, sunset: null, state: 'unavailable', progress: null, nightProgress: null};
  const {latitude, longitude, timezone} = city ?? {};
  const time = now instanceof Date ? now.getTime() : NaN;
  if (!Number.isFinite(time) || !Number.isFinite(latitude) || Math.abs(latitude) > 90
    || !Number.isFinite(longitude) || Math.abs(longitude) > 180 || !timezone) return result;
  let date;
  try {
    date = localDay(time, timezone);
  } catch (error) {
    if (error instanceof RangeError) return result;
    throw error;
  }

  const key = [date, timezone, latitude, longitude].join('|');
  if (!days.has(key)) {
    if (days.size >= 32) days.delete(days.keys().next().value);
    days.set(key, calculateDay(date, city));
  }
  const {sunrise, sunset, events} = days.get(key);
  const nextIndex = events.findIndex(event => event.time > time);
  const previous = nextIndex < 0 ? events.at(-1) : events[nextIndex - 1];
  const next = events[nextIndex];
  const above = previous?.rising ?? heightAboveHorizon(time, latitude, longitude) >= 0;
  if (sunrise === null && sunset === null) {
    result.state = above ? 'polar-day' : 'polar-night';
    return result;
  }
  result.sunrise = sunrise === null ? null : new Date(sunrise);
  result.sunset = sunset === null ? null : new Date(sunset);
  result.state = above ? 'day' : 'night';
  if (previous && next) {
    const fraction = (time - previous.time) / (next.time - previous.time);
    if (above) result.progress = fraction;
    else result.nightProgress = fraction;
  }
  return result;
}
