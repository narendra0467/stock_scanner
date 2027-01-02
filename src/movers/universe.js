export const INDEX_URL = 'https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv';

export const DEFAULT_STOCKS = ['AAPL', 'MSFT', 'GOOGL', 'AMZN', 'META', 'NVDA', 'TSLA'];

export const GROUPS = Object.fromEntries(Object.entries({
  'Memory and storage': 'MU SNDK WDC STX',
  'Cybersecurity': 'CRWD ZS PANW FTNT OKTA NET S CHKP RBRK QLYS TENB',
  'AI chips': 'NVDA AMD AVGO TSM MRVL INTC QCOM ARM',
  'Chip equipment': 'AMAT LRCX KLAC ASML TER',
  'Networking and optical': 'ANET CSCO CIEN COHR LITE CRDO ALAB',
  'AI servers and data centers': 'DELL SMCI HPE NTAP ORCL',
  'AI cloud and miners': 'NBIS IREN CRWV APLD CIFR WULF',
  'Business software': 'CRM NOW ADBE WDAY INTU HUBS TEAM',
  'Quantum computing': 'IONQ RGTI QBTS QUBT',
  'Nuclear': 'OKLO SMR CEG VST CCJ LEU BWXT',
  'Power equipment': 'GEV ETN VRT PWR BE CAT CMI',
  'Crypto stocks': 'COIN HOOD MSTR MARA RIOT CRCL',
  'Space and drones': 'RKLB ASTS LUNR PL KTOS',
  'Defense': 'LMT RTX NOC GD LHX',
  'Oil producers': 'XOM CVX COP EOG OXY DVN FANG',
  'Gold miners': 'NEM AEM KGC GFI WPM',
  'Steel': 'NUE STLD CLF RS',
  'Big banks': 'JPM BAC WFC C USB PNC',
  'Homebuilders and home stores': 'DHI LEN PHM NVR TOL HD LOW',
  'Airlines': 'DAL UAL LUV AAL',
  'Restaurants': 'MCD SBUX CMG YUM DPZ',
  'Big drugmakers': 'LLY JNJ PFE MRK ABBV BMY NVO',
}).map(([name, symbols]) => [name, symbols.split(' ')]));

export const FUNDS = {
  'Information Technology': 'XLK', Financials: 'XLF', Energy: 'XLE',
  'Health Care': 'XLV', 'Consumer Discretionary': 'XLY', 'Consumer Staples': 'XLP',
  Industrials: 'XLI', Utilities: 'XLU', Materials: 'XLB', 'Real Estate': 'XLRE',
  'Communication Services': 'XLC',
};

export const validSymbol = value => /^[A-Z][A-Z0-9]{0,8}([.-][A-Z]{1,2})?$/.test(value);

export function constituents(csv) {
  const [header, ...lines] = csv.trim().split(/\r?\n/);
  if (!header.startsWith('Symbol,Security,GICS Sector,')) throw new Error('Unrecognized S&P 500 data format.');
  const index = {};
  for (const line of lines) {
    // Read only the first three fields, including quoted commas and escaped quotes.
    const match = /^([^,]+),("(?:[^"]|"")*"|[^,]*),([^,]+),/.exec(line);
    if (!match || !validSymbol(match[1]) || !Object.hasOwn(FUNDS, match[3])) {
      throw new Error('Invalid symbol or sector in the S&P 500 list.');
    }
    index[match[1]] = { name: match[2].replace(/^"|"$/g, '').replaceAll('""', '"'), sector: match[3] };
  }
  if (Object.keys(index).length < 490 || new Set(Object.values(index).map(x => x.sector)).size !== 11) {
    throw new Error('The S&P 500 list is incomplete.');
  }
  return index;
}
