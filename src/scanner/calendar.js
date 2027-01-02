import { shift } from './signals.js';

const holidays = new Map();
const dow = date => new Date(date).getUTCDay();
function closures(year) {
  if (holidays.has(year)) return holidays.get(year);
  const iso = (month,day) => new Date(Date.UTC(year,month-1,day)).toISOString().slice(0,10);
  const nth = (month,weekday,n) => shift(iso(month,1), (weekday + 7 - dow(iso(month,1))) % 7 + (n-1)*7);
  const observe = date => shift(date, dow(date) === 6 ? -1 : dow(date) === 0 ? 1 : 0);
  // Gregorian Easter, for the Good Friday market holiday.
  const f = Math.floor, a=year%19, b=f(year/100), c=year%100;
  const h=(19*a+b-f(b/4)-f((b-f((b+8)/25)+1)/3)+15)%30;
  const l=(32+2*(b%4)+2*f(c/4)-h-c%4)%7;
  const paschal=h+l-7*f((a+11*h+22*l)/451)+114;
  const june = iso(6,1);
  const days = new Set([nth(1,1,3),nth(2,1,3),shift(iso(f(paschal/31),paschal%31+1),-2),
    shift(june,-((dow(june)+6)%7 || 7)), observe(iso(7,4)), nth(9,1,1),nth(11,4,4),observe(iso(12,25))]);
  if (dow(iso(1,1)) !== 6) days.add(observe(iso(1,1)));
  if (year >= 2022) days.add(observe(iso(6,19)));
  if (year === 2025) days.add('2025-01-09');
  if (year === 2018) days.add('2018-12-05');
  holidays.set(year,days);
  return days;
}
export function session(date) {
  return dow(date) % 6 !== 0 && !closures(+date.slice(0,4)).has(date);
}
export function nextSession(date, n=1) {
  do { date=shift(date,n); } while (!session(date));
  return date;
}
export function weekComplete(date) {
  return dow(nextSession(date)) <= dow(date);
}
export function isMonthly(date) {
  const friday = shift(date, (5-dow(date)+7)%7);
  return +friday.slice(-2) >= 15 && +friday.slice(-2) <= 21 &&
    date === (session(friday) ? friday : nextSession(friday,-1));
}
export function tradingDays(from, to) {
  let n=0;
  for (let d=shift(from,1); d<=to; d=shift(d,1)) if (session(d)) n++;
  return n;
}
export function easternHour(ms=Date.now()) {
  return +new Date(ms).toLocaleString('en-US',{ timeZone:'America/New_York', hourCycle:'h23', hour:'2-digit' });
}
