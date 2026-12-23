export async function resolve(specifier, context, next) {
  if (specifier === 'sdk' || specifier === 'sdk/db') {
    return { url: new URL('./fake-sdk.js', import.meta.url).href, shortCircuit: true };
  }
  return next(specifier, context);
}
