/**
 * Updates over the air reach every installed app with the same version, so code that
 * needs a new native part must come with a new version. When this list changes, raise
 * "version" in app.json and update both lines here.
 */
import app from '../app.json';
import pkg from '../package.json';

const VERSION = '1.3.0';
const NATIVE = [
  '@expo/vector-icons',
  '@react-native-async-storage/async-storage',
  '@react-native-community/netinfo',
  '@sentry/react-native',
  'expo-asset',
  'expo-audio',
  'expo-background-fetch',
  'expo-blur',
  'expo-camera',
  'expo-clipboard',
  'expo-constants',
  'expo-document-picker',
  'expo-file-system',
  'expo-font',
  'expo-haptics',
  'expo-image-picker',
  'expo-linear-gradient',
  'expo-linking',
  'expo-notifications',
  'expo-print',
  'expo-router',
  'expo-secure-store',
  'expo-sharing',
  'expo-splash-screen',
  'expo-status-bar',
  'expo-store-review',
  'expo-task-manager',
  'expo-updates',
  'expo-web-browser',
  'react-native',
  'react-native-gesture-handler',
  'react-native-purchases',
  'react-native-reanimated',
  'react-native-safe-area-context',
  'react-native-screens',
  'react-native-svg',
  'react-native-web',
  'react-native-worklets',
];

test('new native parts never reach installed apps without a new version', () => {
  const native = Object.keys(pkg.dependencies).filter((name) => /^(@?expo(-|\/)|@?react-native|@sentry\/react-native)/.test(name)).sort();
  expect({ version: app.expo.version, policy: app.expo.runtimeVersion.policy, native }).toEqual({ version: VERSION, policy: 'appVersion', native: NATIVE });
});
