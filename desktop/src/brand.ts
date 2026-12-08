declare const __APP_NAME__: string

/** The product name baked in at build time (`vite.config.ts` `define`);
 * `ZenAgent` when the bundler did not define one (node --test, plain vite). */
export const APP_NAME: string =
  typeof __APP_NAME__ === 'string' && __APP_NAME__.trim() !== '' ? __APP_NAME__ : 'ZenAgent'
