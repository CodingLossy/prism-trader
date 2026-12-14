// GitHub project sites serve the web export under /<repository>.
module.exports = ({ config }) => {
  const preview = process.env.EXPO_PUBLIC_PRISM_PREVIEW === '1';
  if (preview || process.env.PRISM_VARIANT === 'personal') {
    const suffix = preview ? '.preview' : '.personal';
    config = {
      ...config,
      name: preview ? 'Prism Preview' : 'Prism Personal',
      android: { ...config.android, package: config.android.package + suffix, allowBackup: false },
      ios: { ...config.ios, bundleIdentifier: config.ios.bundleIdentifier + suffix },
    };
  }
  const baseUrl = process.env.PRISM_DEMO_BASE;
  if (!baseUrl) return config;
  if (!/^\/[A-Za-z0-9_-][A-Za-z0-9._-]*$/.test(baseUrl)) {
    throw new Error('PRISM_DEMO_BASE must be a single repository path such as /prism-trader');
  }
  return { ...config, experiments: { ...config.experiments, baseUrl } };
};
