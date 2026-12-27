/* global jest */
// Icon fonts count as loaded. Otherwise every icon updates itself after the test has moved on.
jest.mock('expo-font', () => ({ ...jest.requireActual('expo-font'), isLoaded: () => true }));
// The phone's side of the developer menu, which React Native's own test setup leaves incomplete.
jest.mock('react-native/src/private/specs_DEPRECATED/modules/NativeDevSettings', () => ({
  __esModule: true,
  default: { addMenuItem: jest.fn(), reload: jest.fn(), addListener: jest.fn(), removeListeners: jest.fn() },
}));
