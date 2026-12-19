// GitHub project sites serve the web export under /<repository>.
module.exports = ({ config }) => {
  const preview = process.env.EXPO_PUBLIC_PRISM_PREVIEW === '1';
  const cloud = process.env.PRISM_VARIANT === 'cloudtest';
  if (cloud && (preview || process.env.EXPO_PUBLIC_PRISM_CLOUD !== '1')) {
    throw Error('cloudtest requires cloud access and cannot run in preview mode');
  }
  if (preview || cloud || process.env.PRISM_VARIANT === 'personal') {
    const suffix = preview ? '.preview' : cloud ? '.cloudtest' : '.personal';
    config = {
      ...config,
      name: preview ? 'Prism Preview' : cloud ? 'Prism Cloud Test' : 'Prism Personal',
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
