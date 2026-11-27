import assert from 'node:assert/strict';
import {test} from 'node:test';
import {solarDay} from '../web/modules/dashboard/widgets/clock-solar.js';

const jfk = {latitude: 40.65, longitude: -73.7833, timezone: 'America/New_York'};
const tromso = {latitude: 69.6492, longitude: 18.9553, timezone: 'Europe/Oslo'};
const localDate = (date, timeZone) => new Intl.DateTimeFormat('sv-SE', {timeZone}).format(date);
const values = (city, timestamp) => solarDay(new Date(timestamp), city);

test('both events agree with the US Naval Observatory for JFK on the spring DST transition', () => {
  // USNO Complete Sun and Moon Data, JFK, 2026-03-08: 06:18 and 17:54 EST, or 07:18 and 18:54 EDT.
  const before = values(jfk, '2026-03-08T06:55Z');
  const after = values(jfk, '2026-03-08T07:05Z');
  assert.deepEqual(before.sunrise, after.sunrise);
  assert.deepEqual(before.sunset, after.sunset);
  assert.ok(Math.abs(after.sunrise - Date.parse('2026-03-08T11:18Z')) < 60_000);
  assert.ok(Math.abs(after.sunset - Date.parse('2026-03-08T22:54Z')) < 60_000);
  assert.equal(after.state, 'night');
});

test('local date rolls over in UTC+14 while UTC and the American calendar are still a day behind', () => {
  const island = {latitude: 1.87, longitude: -157.4, timezone: 'Pacific/Kiritimati'};
  const before = values(island, '2026-11-27T09:59:59Z');
  const now = new Date('2026-11-27T10:00Z');
  const after = solarDay(now, island);
  for (const event of ['sunrise','sunset']) {
    assert.equal(localDate(before[event], island.timezone), '2026-11-27');
    assert.equal(localDate(after[event], island.timezone), '2026-11-28');
    assert.equal(localDate(solarDay(now, jfk)[event], jfk.timezone), '2026-11-27');
  }
  assert.equal(after.sunrise.toISOString().slice(0, 10), '2026-11-27');
  assert.equal(after.sunset.toISOString().slice(0, 10), '2026-11-28');
  assert.ok(after.sunrise < after.sunset);
});

test('changing cities in the same time zone changes the events on the same date', () => {
  const paris = {latitude: 48.86, longitude: 2.35, timezone: 'Europe/Paris'};
  const brest = {latitude: 48.39, longitude: -4.49, timezone: paris.timezone};
  const now = new Date('2026-11-27T10:00Z');
  const a = solarDay(now, paris);
  const b = solarDay(now, brest);
  assert.ok(b.sunrise - a.sunrise > 20 * 60_000);
  assert.ok(b.sunset - a.sunset > 20 * 60_000);
});

test('day and night markers advance through adjacent events, including across midnight', () => {
  const {sunrise, sunset} = values(jfk, '2026-03-08T16:00Z');
  const midpoint = new Date((+sunrise + +sunset) / 2);
  assert.equal(solarDay(sunrise, jfk).state, 'day');
  assert.equal(solarDay(sunrise, jfk).progress, 0);
  assert.ok(Math.abs(solarDay(midpoint, jfk).progress - 0.5) < 0.0001);
  assert.equal(solarDay(sunset, jfk).state, 'night');
  assert.equal(solarDay(sunset, jfk).nightProgress, 0);
  const before = values(jfk, '2026-03-09T03:59Z');
  const after = values(jfk, '2026-03-09T04:01Z');
  assert.equal(after.progress, null);
  assert.ok(before.nightProgress > 0 && after.nightProgress > before.nightProgress && after.nightProgress < 1);
});

test('uses the previous sunrise on civil dates when sunset occurs first', () => {
  const reykjavik = {latitude: 64.1466, longitude: -21.9426, timezone: 'Atlantic/Reykjavik'};
  const nearSunset = values(reykjavik, '2026-06-21T00:00Z');
  assert.ok(nearSunset.sunset < nearSunset.sunrise);
  assert.equal(nearSunset.state, 'day');
  assert.ok(nearSunset.progress > 0.99 && nearSunset.progress < 1);
  const atNight = values(reykjavik, '2026-06-21T01:00Z');
  assert.equal(atNight.state, 'night');
  assert.ok(atNight.nightProgress > 0 && atNight.nightProgress < 1);
});

test('polar seasons omit both nonexistent events; a day with just one event preserves it', () => {
  for (const [month, state] of [['06', 'polar-day'], ['12', 'polar-night']]) {
    const result = values(tromso, `2026-${month}-21T12:00Z`);
    assert.deepEqual(result, {sunrise: null, sunset: null, state, progress: null, nightProgress: null});
  }
  const transition = values(tromso, '2026-05-16T12:00Z');
  assert.equal(localDate(transition.sunrise, tromso.timezone), '2026-05-16');
  assert.equal(transition.sunset, null);
  assert.equal(transition.state, 'day');
});

test('missing coordinates cannot become zero by coercion; zero is valid at the equator', () => {
  const now = new Date('2026-11-27T12:00Z');
  for (const city of [null, {timezone: 'UTC'}, {...jfk, latitude: null}, {...jfk, longitude: ''},
    {...jfk, latitude: 91}, {...jfk, longitude: -181}, {...jfk, timezone: 'Not/A_Zone'}]) {
    assert.deepEqual(solarDay(now, city), {sunrise: null, sunset: null, state: 'unavailable', progress: null, nightProgress: null});
  }
  assert.equal(solarDay(now, {timezone: 'UTC', latitude: 0, longitude: 0}).state, 'day');
});
