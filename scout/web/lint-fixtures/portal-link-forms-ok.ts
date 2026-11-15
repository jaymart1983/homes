// The self-test lints this text with the file name src/lib/listing/links.ts. It must pass there.
// With each other file name it must fail. Only that module can hold the two link forms.
export const REDFIN_ORIGIN = 'https://www.redfin.com';
export const ZILLOW_HOME = 'https://www.zillow.com/homedetails/';
// A host name with no "//" is permitted in each file.
export const DENIED = ['redfin.com', 'zillow.com'];
