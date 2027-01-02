// Print a fresh, complete report. Delivery is handled separately by the scheduler.
import { snapshot } from './market.js';

const key = process.argv[2];
if (!['day', 'week', 'month'].includes(key)) throw new Error('Choose day, week or month.');
const data = await snapshot({ groupsOnly: true });
if (data.missing.length) throw new Error('Incomplete prices for ' + data.missing.join(', ') + '. Digest withheld.');
if (data.periods.day.intraday) throw new Error('US session still open. Run after the close.');
console.log(data.previews[key]);
