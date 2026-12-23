// The self-test lints this text with the file name src/lib/listing/links.ts. It must fail there.
// Each line is a link form that is not one of the three permitted forms.
export const ZILLOW_SEARCH = 'https://www.zillow.com/homes/for_sale/';
export const ZILLOW_ORIGIN = 'https://www.zillow.com';
export const REDFIN_HTTP = 'http://www.redfin.com';
export const REALTOR = 'https://www.realtor.com';
export const REDFIN_PAGE = /^https:\/\/www\.redfin\.com\//;
export const zillow = (zpid: string) => `https://www.zillow.com/homedetails/${zpid}_zpid/`;
export const zillowAddress = (slug: string) => `https://www.zillow.com/homes/${slug}_rb/`;
