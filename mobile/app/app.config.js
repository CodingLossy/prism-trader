// GitHub project sites serve the web export under /<repository>.
module.exports = ({ config }) => {
  if (process.env.EXPO_PUBLIC_PRISM_PREVIEW === '1') {
    config = {
      ...config,
      name: 'Prism Preview',
      android: { ...config.android, package: config.android.package + '.preview' },
      ios: { ...config.ios, bundleIdentifier: config.ios.bundleIdentifier + '.preview' },
    };
  }
  const baseUrl = process.env.PRISM_DEMO_BASE;
  if (!baseUrl) return config;
  if (!/^\/[A-Za-z0-9_-][A-Za-z0-9._-]*$/.test(baseUrl)) {
    throw new Error('PRISM_DEMO_BASE must be a single repository path such as /prism-trader');
  }
  return { ...config, experiments: { ...config.experiments, baseUrl } };
};
