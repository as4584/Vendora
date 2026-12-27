import React from 'react';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import RootLayout from '../app/_layout';
import Index from '../app/index';
import AuthLayout from '../app/(auth)/_layout';
import TabsLayout, { headerLeft } from '../app/(tabs)/_layout';
import { screenLayout } from '../components/FreshEachVisit';
import { Text, TextInput } from 'react-native';

let mockFocused = true;
let mockTabsOptions: any;
const mockReplace = jest.fn();
const mockNavigate = jest.fn();
const mockBack = jest.fn();
let mockCanGoBack = true;
const mockRedirect = jest.fn(() => null);
const mockStack = jest.fn(() => null);
const mockTabsScreen = jest.fn(() => null);
const mockSegments: string[] = [];
let mockAuthState: { isAuthenticated: boolean; isLoading: boolean; user?: { id: string } } = {
  isAuthenticated: false, isLoading: false,
};

jest.mock('expo-router', () => {
  const ReactModule = require('react');
  const Tabs = ({ children, screenOptions }: { children: React.ReactNode; screenOptions: any }) => {
    mockTabsOptions = screenOptions;
    return ReactModule.createElement(ReactModule.Fragment, null, children);
  };
  Tabs.Screen = (props: unknown) => mockTabsScreen(props);
  return {
    Slot: () => null,
    Redirect: (props: unknown) => mockRedirect(props),
    Stack: (props: unknown) => mockStack(props),
    Tabs,
    useIsFocused: () => mockFocused,
    useSegments: () => mockSegments,
    useRouter: () => ({ replace: mockReplace, navigate: mockNavigate, back: mockBack, canGoBack: () => mockCanGoBack }),
  };
});

jest.mock('../context/auth', () => {
  const ReactModule = require('react');
  return {
    AuthProvider: ({ children }: { children: React.ReactNode }) =>
      ReactModule.createElement(ReactModule.Fragment, null, children),
    useAuth: () => mockAuthState,
  };
});

jest.mock('../services/onboarding', () => ({
  checkOnboarding: jest.fn(async () => 'done'),
  subscribeOnboarding: jest.fn(() => () => undefined),
  allowedDuringOnboarding: jest.fn(() => true),
}));
jest.mock('../services/pushAlerts', () => ({
  syncPushToken: jest.fn(async () => false),
  maybePromptSaleAlerts: jest.fn(async () => undefined),
}));
const mockStopFresh = jest.fn();
const mockFresh = jest.fn(() => mockStopFresh);
jest.mock('../services/scanInventory', () => ({ keepScanIndexFresh: () => mockFresh() }));
let mockIntroSeen = true;
jest.mock('expo-splash-screen', () => ({ preventAutoHideAsync: jest.fn(async () => true), hideAsync: jest.fn(async () => true) }));
jest.mock('../components/BrandIntro', () => {
  const { Text } = require('react-native');
  return {
    hasSeenIntro: async () => mockIntroSeen,
    BrandLoader: () => <Text>brand-loader</Text>,
    BrandIntro: ({ onDone }: { onDone: () => void }) => <Text onPress={onDone}>brand-intro</Text>,
  };
});
jest.mock('expo-status-bar', () => ({ StatusBar: () => null }));
jest.mock('react-native-safe-area-context', () => {
  const ReactModule = require('react');
  return {
    SafeAreaProvider: ({ children }: { children: React.ReactNode }) =>
      ReactModule.createElement(ReactModule.Fragment, null, children),
    useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 4, left: 0 }),
  };
});
jest.mock('../components/ui', () => ({ Icon: () => null }));
jest.mock('../services/offline', () => ({
  initOfflineSync: jest.fn(),
  isOnline: () => true,
  subscribeNetwork: () => () => {},
  subscribeSync: () => () => {},
  getSyncState: async () => ({ pending: 0, lastSync: null }),
}));

describe('router layouts', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockSegments.splice(0);
    mockAuthState = { isAuthenticated: false, isLoading: false };
    mockIntroSeen = true;
  });

  it('shows a loader while authentication state is being restored', async () => {
    mockAuthState = { isAuthenticated: false, isLoading: true };
    const screen = render(<RootLayout />);
    await act(async () => {});
    expect(screen.getByText('brand-loader')).toBeTruthy();
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('keeps the scan index fresh only while someone is signed in', async () => {
    const screen = render(<RootLayout />);
    await act(async () => {});
    expect(mockFresh).not.toHaveBeenCalled();
    mockAuthState = { isAuthenticated: true, isLoading: false, user: { id: 'seller' } };
    screen.rerender(<RootLayout />);
    await waitFor(() => expect(mockFresh).toHaveBeenCalledTimes(1));
    screen.unmount();
    expect(mockStopFresh).toHaveBeenCalledTimes(1);
  });

  it('plays the branded intro on first open, then continues into the app', async () => {
    mockIntroSeen = false;
    mockSegments.push('(tabs)');
    const screen = render(<RootLayout />);
    await waitFor(() => expect(screen.getByText('brand-intro')).toBeTruthy());
    fireEvent.press(screen.getByText('brand-intro'));
    await waitFor(() => expect(screen.queryByText('brand-intro')).toBeNull());
    expect(mockReplace).toHaveBeenCalledWith('/(auth)/login');
  });

  it('redirects signed-out users to login outside the auth group', async () => {
    mockSegments.push('(tabs)');
    render(<RootLayout />);
    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith('/(auth)/login'));
  });

  it('keeps signed-out users in auth and sends signed-in users to dashboard', async () => {
    mockSegments.push('(auth)');
    const screen = render(<RootLayout />);
    await waitFor(() => expect(mockReplace).not.toHaveBeenCalled());

    mockAuthState = { isAuthenticated: true, isLoading: false };
    screen.rerender(<RootLayout />);
    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith('/(tabs)/dashboard'));
  });

  it('renders the root index redirect and auth stack configuration', () => {
    render(<Index />);
    expect(mockRedirect).toHaveBeenCalledWith({ href: '/(auth)/login' });

    render(<AuthLayout />);
    expect(mockStack).toHaveBeenCalledWith(
      expect.objectContaining({
        screenOptions: expect.objectContaining({ headerShown: false, animation: 'slide_from_right' }),
      }),
    );
  });

  it('registers visible and hidden tab routes with safe-area padding', () => {
    mockAuthState = { isAuthenticated: true, isLoading: false, user: { id: 'seller' } };
    render(<TabsLayout />);
    expect(mockTabsScreen).toHaveBeenCalledTimes(37);
    const routeNames = mockTabsScreen.mock.calls.map(([props]) => props.name);
    expect(routeNames).toEqual([
      'dashboard',
      'inventory/index',
      'inventory/scan',
      'inventory/sale',
      'more',
      'inventory/invoices',
      'settings',
      'inventory/[id]',
      'inventory/edit',
      'inventory/invoice-preview',
      'inventory/components/ItemQuickSheet',
      'inventory/import',
      'inventory/batch-scan',
      'inventory/match',
      'inventory/add-costs',
      'inventory/aging',
      'inventory/trade',
      'inventory/add',
      'inventory/new',
      'inventory/locations',
      'inventory/location',
      'inventory/labels',
      'inventory/label',
      'inventory/restock',
      'inventory/units',
      'inventory/deleted',
      'settings/sync-center',
      'settings/import-sales',
      'settings/subscription',
      'settings/analytics',
      'settings/support',
      'settings/show-summary',
      'settings/tax-pack',
      'settings/barcode-rules',
      'settings/catalog-admin',
      'customers/index',
      'customers/[id]',
    ]);
    const hidden = mockTabsScreen.mock.calls.find(([props]) => props.name === 'inventory/[id]')?.[0];
    expect(hidden.options.href).toBeNull();
    // Invoices and Settings are now reachable via the "More" menu, not the tab bar.
    const invoices = mockTabsScreen.mock.calls.find(([props]) => props.name === 'inventory/invoices')?.[0];
    expect(invoices.options.href).toBeNull();
    // The big center button always starts a fresh scan.
    const scan = mockTabsScreen.mock.calls.find(([props]) => props.name === 'inventory/scan')?.[0];
    fireEvent.press(render(scan.options.tabBarButton()).getByLabelText('Scan'));
    expect(mockNavigate).toHaveBeenCalledWith({ pathname: '/inventory/scan', params: { new: expect.any(String) } });
    // Non-tab routes must never leak into the tab bar.
    for (const name of ['inventory/edit', 'inventory/invoice-preview', 'inventory/components/ItemQuickSheet']) {
      expect(mockTabsScreen.mock.calls.find(([props]) => props.name === name)?.[0].options.href).toBeNull();
    }
    expect(mockTabsOptions({ route: { name: 'inventory/label' } })).toMatchObject({ headerLeft: expect.any(Function), tabBarBackground: expect.any(Function) });
    render(mockTabsOptions({ route: { name: 'more' } }).tabBarLabel({ color: 'red', children: 'More' })).getByText('More');
    const dashboard = mockTabsScreen.mock.calls[0][0];
    expect(dashboard.options.tabBarIcon({ focused: true })).toBeTruthy();
  });

  it('every page opened from another page has a way back', () => {
    for (const name of ['dashboard', 'inventory/index', 'inventory/scan', 'more', 'inventory/sale']) expect(headerLeft({ name })).toBeUndefined();
    expect(headerLeft({ name: 'inventory/sale', params: { add: 'x' } })).toBeDefined();
    const back = render(headerLeft({ name: 'inventory/label' })!());
    fireEvent.press(back.getByLabelText('Back'));
    expect(mockBack).toHaveBeenCalled();
    mockCanGoBack = false;
    fireEvent.press(back.getByLabelText('Back'));
    expect(mockNavigate).toHaveBeenLastCalledWith('/inventory');
    mockCanGoBack = true;
  });

  it('does not mount any private tab routes while signed out', () => {
    render(<TabsLayout />);
    expect(mockTabsScreen).not.toHaveBeenCalled();
  });
});

it('forgets an edit form when it is left or opened for another item, and keeps the cart', () => {
  const page = (name: string, id: string) => screenLayout({ route: { name, params: { id } }, children: <TextInput testID="form" defaultValue="" /> });
  const node = (screen: ReturnType<typeof render>) => screen.UNSAFE_getByType(TextInput).instance;
  const edit = render(page('inventory/edit', 'a'));
  const first = node(edit);
  edit.rerender(page('inventory/edit', 'a'));
  expect(node(edit)).toBe(first);
  edit.rerender(page('inventory/edit', 'b'));
  expect(node(edit)).not.toBe(first);
  mockFocused = false;
  edit.rerender(page('inventory/edit', 'c'));
  expect(edit.queryByTestId('form')).toBeNull();
  const sale = render(screenLayout({ route: { name: 'inventory/sale' }, children: <Text>cart</Text> }));
  expect(sale.getByText('cart')).toBeTruthy();
  mockFocused = true;
});
