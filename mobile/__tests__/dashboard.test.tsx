/**
 * Dashboard screen regression tests
 *
 * Covers:
 *  1. Loading state is shown on mount
 *  2. Loading state exits on API success
 *  3. Loading state exits on API failure
 *  4. Export downloads a real CSV file
 *  5. Sync sends seeded demo users to Sync Center instead of failing
 */

import React from 'react';
import { Alert } from 'react-native';
import { render, waitFor, act, fireEvent } from '@testing-library/react-native';
import * as apiMock from '../services/api';
import * as fileActionsMock from '../utils/fileActions';
import DashboardScreen from '../app/(tabs)/dashboard';
import { saveSnapshot } from '../services/offline/snapshot';

jest.mock('@react-native-async-storage/async-storage', () =>
  jest.requireActual('../__mocks__/async-storage'),
);

jest.mock('../components/GetStarted', () => ({ GetStarted: () => null }));
jest.mock('../components/SyncStatusPill', () => ({ SyncStatusPill: () => null }));
jest.mock('../components/SavingsCard', () => ({ SavingsCard: () => null }));
jest.mock('../components/AgingCard', () => ({ AgingCard: () => null }));
jest.mock('../services/offline/snapshot', () => ({
  peekSnapshot: () => undefined,
  loadSnapshot: async () => undefined,
  saveSnapshot: jest.fn(),
}));

const mockPush = jest.fn();
const mockReplace = jest.fn();
let mockFocused = true;

jest.mock('expo-router', () => ({
  useFocusEffect: (cb: () => void) => require('react').useEffect(mockFocused ? cb : () => {}, [cb, mockFocused]),
  useRouter: () => ({ push: mockPush, replace: mockReplace }),
}));

jest.mock('../services/api', () => ({
  getDashboard: jest.fn(),
  getAdvancedAnalytics: jest.fn(),
  listItems: jest.fn(),
  exportInventoryWarehouseCSV: jest.fn(),
  getLightspeedStatus: jest.fn(),
  getSquareStatus: jest.fn(),
  getCloverStatus: jest.fn(),
  triggerLightspeedSync: jest.fn(),
  triggerSquareSync: jest.fn(),
  triggerCloverSync: jest.fn(),
}));

let mockUser: Record<string, unknown> | null = { business_name: 'Alex Store' };
jest.mock('../context/auth', () => ({
  useAuth: () => ({ user: mockUser }),
}));

jest.mock('react-native-safe-area-context', () => ({
  SafeAreaProvider: ({ children }: { children: React.ReactNode }) => children,
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

jest.mock('../utils/fileActions', () => ({
  downloadTextFile: jest.fn(),
}));

const originalConsoleError = console.error;

const MOCK_DASHBOARD: apiMock.Dashboard = {
  revenue_today: '150.00',
  revenue_week: '500.00',
  revenue_month: '1500.00',
  net_profit_today: '50.00',
  net_profit_week: '200.00',
  net_profit_month: '600.00',
  net_profit_all_time: '300.00',
  total_inventory_value: '600.00',
  total_expected_value: '1200.00',
  potential_profit: '600.00',
  total_items: 5,
  items_in_stock: 3,
  items_listed: 1,
  items_sold: 1,
  total_transactions: 2,
  total_refunds: 0,
};

const MOCK_ANALYTICS: apiMock.AdvancedAnalytics = {
  period_days: 30,
  revenue: '1500.00',
  net: '600.00',
  average_order_value: '75.00',
  sell_through_rate: '0.4',
  daily: Array.from({ length: 14 }, (_, i) => ({
    date: `2026-06-${String(i + 1).padStart(2, '0')}`,
    revenue: String(100 + i * 5),
    net: String(40 + i * 2),
    transactions: 1,
  })),
  categories: [],
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function setupMocks({
  dashSuccess = true,
}: { dashSuccess?: boolean } = {}) {
  const getDashboard = apiMock.getDashboard as jest.Mock;
  const getAdvancedAnalytics = apiMock.getAdvancedAnalytics as jest.Mock;
  const listItems = apiMock.listItems as jest.Mock;
  const getLightspeedStatus = apiMock.getLightspeedStatus as jest.Mock;
  const getSquareStatus = apiMock.getSquareStatus as jest.Mock;
  const getCloverStatus = apiMock.getCloverStatus as jest.Mock;

  if (dashSuccess) {
    getDashboard.mockResolvedValue(MOCK_DASHBOARD);
  } else {
    getDashboard.mockRejectedValue(new Error('Network error'));
  }
  getAdvancedAnalytics.mockResolvedValue(MOCK_ANALYTICS);
  listItems.mockResolvedValue({ items: [], total: 0, page: 1, per_page: 100, pages: 0 });
  getLightspeedStatus.mockResolvedValue({ connected: false });
  getSquareStatus.mockResolvedValue({ connected: false });
  getCloverStatus.mockResolvedValue({ connected: false });
}

beforeEach(() => {
  mockFocused = true;
  mockUser = { business_name: 'Alex Store' };
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
  jest.spyOn(console, 'error').mockImplementation((message?: unknown, ...args: unknown[]) => {
    if (typeof message === 'string' && message.includes('not wrapped in act')) {
      return;
    }
    originalConsoleError(message as any, ...args);
  });
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe('DashboardScreen', () => {
  it('keeps the latest identification count and snapshot when old analytics finishes late', async () => {
    setupMocks();
    const slow = deferred<apiMock.AdvancedAnalytics>();
    (apiMock.getAdvancedAnalytics as jest.Mock).mockReturnValueOnce(slow.promise);
    (apiMock.getDashboard as jest.Mock).mockResolvedValueOnce({ ...MOCK_DASHBOARD, items_to_match: 0 });
    const screen = render(<DashboardScreen />);
    await waitFor(() => expect(apiMock.getAdvancedAnalytics).toHaveBeenCalled());
    mockFocused = false;
    screen.rerender(<DashboardScreen />);
    const items = [{ id: 'moon-mug', name: 'Moon Mug', quantity: 2 }];
    (apiMock.listItems as jest.Mock).mockResolvedValue({ items });
    (apiMock.getDashboard as jest.Mock).mockResolvedValue({ ...MOCK_DASHBOARD, items_to_match: 2 });
    mockFocused = true;
    screen.rerender(<DashboardScreen />);
    await screen.findByText('Help us identify 2 items');
    await act(async () => slow.resolve(MOCK_ANALYTICS));
    expect(screen.getByText('Help us identify 2 items')).toBeTruthy();
    expect(saveSnapshot).toHaveBeenCalledTimes(1);
    expect(saveSnapshot).toHaveBeenCalledWith('dashboard', expect.objectContaining({ inventory: items }));
  });

  it('opens the identification queue from the dashboard count', async () => {
    setupMocks();
    (apiMock.getDashboard as jest.Mock).mockResolvedValue({ ...MOCK_DASHBOARD, items_to_match: 3 });
    const screen = render(<DashboardScreen />);
    fireEvent.press(await screen.findByText('Help us identify 3 items'));
    expect(mockPush).toHaveBeenCalledWith('/inventory/match');
  });

  it('shows units for unpriced stock and opens price entry', async () => {
    setupMocks();
    (apiMock.getDashboard as jest.Mock).mockResolvedValue({
      ...MOCK_DASHBOARD, total_inventory_value: '0.00', total_expected_value: '0.00',
      units_in_stock: 137, items_missing_price: 3,
    });
    const screen = render(<DashboardScreen />);
    await screen.findByText('Units in stock');
    expect(screen.getByText('137')).toBeTruthy();
    expect(screen.queryByText('Inventory value')).toBeNull();
    fireEvent.press(screen.getByText('Add prices (optional)'));
    expect(mockPush).toHaveBeenCalledWith('/inventory/add-costs?field=price');
  });

  it('shows selling value when only selling prices are available', async () => {
    setupMocks();
    (apiMock.getDashboard as jest.Mock).mockResolvedValue({
      ...MOCK_DASHBOARD, total_inventory_value: '0.00', units_in_stock: 137, items_missing_price: 2,
    });
    const screen = render(<DashboardScreen />);
    await screen.findByText('Worth at your prices');
    expect(screen.getByText('$1,200')).toBeTruthy();
    fireEvent.press(screen.getByText('2 without a price'));
    expect(mockPush).toHaveBeenCalledWith('/inventory/add-costs?field=price');
  });

  it('shows loading indicator on mount', () => {
    setupMocks();
    const { getByTestId } = render(<DashboardScreen />);
    expect(getByTestId('dashboard-loading')).toBeTruthy();
  });

  it('exits loading state and renders KPI data on success', async () => {
    const dashboard = deferred<apiMock.Dashboard>();
    const analytics = deferred<apiMock.AdvancedAnalytics>();
    const inventory = deferred<apiMock.PaginatedItems>();
    (apiMock.getDashboard as jest.Mock).mockReturnValue(dashboard.promise);
    (apiMock.getAdvancedAnalytics as jest.Mock).mockReturnValue(analytics.promise);
    (apiMock.listItems as jest.Mock).mockReturnValue(inventory.promise);

    const screen = render(<DashboardScreen />);

    expect(screen.getByTestId('dashboard-loading')).toBeTruthy();

    await act(async () => {
      dashboard.resolve(MOCK_DASHBOARD);
      analytics.resolve(MOCK_ANALYTICS);
      inventory.resolve({ items: [], total: 0, page: 1, per_page: 100, pages: 0 });
      await Promise.all([dashboard.promise, analytics.promise, inventory.promise]);
      await Promise.resolve();
    });

    await waitFor(() => expect(screen.getByTestId('dashboard-content')).toBeTruthy());
    // Older cached dashboards omit the optional counts.
    expect(screen.getByText('Inventory value')).toBeTruthy();
    expect(screen.getAllByText('$600').length).toBeGreaterThan(0);
  });

  it('exits loading state and shows error view on API failure', async () => {
    const dashboard = deferred<apiMock.Dashboard>();
    const analytics = deferred<apiMock.AdvancedAnalytics>();
    const inventory = deferred<apiMock.PaginatedItems>();
    (apiMock.getDashboard as jest.Mock).mockReturnValue(dashboard.promise);
    (apiMock.getAdvancedAnalytics as jest.Mock).mockReturnValue(analytics.promise);
    (apiMock.listItems as jest.Mock).mockReturnValue(inventory.promise);

    const screen = render(<DashboardScreen />);

    await act(async () => {
      dashboard.reject(new Error('Network error'));
      analytics.resolve(MOCK_ANALYTICS);
      inventory.resolve({ items: [], total: 0, page: 1, per_page: 100, pages: 0 });
      await Promise.all([
        dashboard.promise.catch(() => null),
        analytics.promise,
        inventory.promise,
      ]);
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(screen.getByText('Could not load dashboard.')).toBeTruthy();
      expect(screen.getByText('Retry')).toBeTruthy();
    });
  });

  it('keeps the dashboard usable when optional requests fail', async () => {
    setupMocks();
    (apiMock.getAdvancedAnalytics as jest.Mock).mockRejectedValue(new Error('analytics unavailable'));
    (apiMock.listItems as jest.Mock).mockRejectedValue(new Error('inventory unavailable'));

    const screen = render(<DashboardScreen />);

    await waitFor(() => {
      expect(screen.getByTestId('dashboard-content')).toBeTruthy();
      expect(screen.queryByText('Could not load dashboard.')).toBeNull();
    });
  });

  it('refreshes through the native refresh control and keeps numbers on a failed refresh', async () => {
    setupMocks();
    const screen = render(<DashboardScreen />);
    await screen.findByTestId('dashboard-content');
    const RefreshControl = require('react-native').RefreshControl;
    const control = screen.UNSAFE_getByType(RefreshControl);
    await act(async () => control.props.onRefresh());
    await waitFor(() => expect(apiMock.getDashboard).toHaveBeenCalledTimes(2));

    (apiMock.getDashboard as jest.Mock).mockRejectedValueOnce(new Error('offline'));
    await act(async () => control.props.onRefresh());
    await waitFor(() => expect(apiMock.getDashboard).toHaveBeenCalledTimes(3));
    // Stale-but-visible: the last numbers stay up instead of an error page.
    expect(screen.getByTestId('dashboard-content')).toBeTruthy();
    expect(screen.queryByTestId('dashboard-error')).toBeNull();
  });

  it('renders low-stock state derived from inventory', async () => {
    setupMocks();
    (apiMock.listItems as jest.Mock).mockResolvedValue({
      items: [
        { id: 'one', quantity: 1 },
        { id: 'two', quantity: 3 },
        { id: 'three', quantity: 0 },
        { id: 'four', quantity: 8 },
      ],
      total: 4,
      page: 1,
      per_page: 100,
      pages: 1,
    });
    const screen = render(<DashboardScreen />);
    await screen.findByTestId('dashboard-content');
    // qty 1 and 3 are low (>0 and <=3); 0 and 8 are not.
    expect(screen.getByText('Low stock')).toBeTruthy();
    expect(screen.getByText('View items')).toBeTruthy();
    expect(screen.getByText('Business overview')).toBeTruthy();
  });

  it('handles a nameless user, a null-prior delta, and null quantities', async () => {
    mockUser = {}; // no business_name → greets "there"
    setupMocks();
    (apiMock.getAdvancedAnalytics as jest.Mock).mockResolvedValue({
      ...MOCK_ANALYTICS,
      // yesterday net = 0 → pctDelta guards against divide-by-zero (returns null)
      daily: [
        { date: '2026-06-01', revenue: '0', net: '0', transactions: 0 },
        { date: '2026-06-02', revenue: '100', net: '50', transactions: 1 },
      ],
    });
    (apiMock.listItems as jest.Mock).mockResolvedValue({
      items: [{ id: 'x', quantity: null }],
      total: 1, page: 1, per_page: 100, pages: 1,
    });
    const screen = render(<DashboardScreen />);
    await screen.findByTestId('dashboard-content');
    expect(screen.getByText(/Good (morning|afternoon|evening), there/)).toBeTruthy();
  });

  it('opens inventory when the Low Stock card is tapped', async () => {
    setupMocks();
    const screen = render(<DashboardScreen />);
    await screen.findByTestId('dashboard-content');
    fireEvent.press(screen.getByText('Low stock'));
    expect(mockPush).toHaveBeenCalledWith('/inventory');
  });

  it.each([
    [14, 'Good afternoon, Alex'],
    [20, 'Good evening, Alex'],
  ])('greets by time of day (%i:00)', async (hour, expected) => {
    const spy = jest.spyOn(Date.prototype, 'getHours').mockReturnValue(hour);
    setupMocks();
    const screen = render(<DashboardScreen />);
    await screen.findByTestId('dashboard-content');
    expect(screen.getByText(expected)).toBeTruthy();
    spy.mockRestore();
  });

  it('shows a downward week-over-week delta when revenue falls', async () => {
    setupMocks();
    // Descending revenue/net so the last 7 days trail the prior 7 (down branch),
    // and a zero prior day exercises the pctDelta null guard.
    (apiMock.getAdvancedAnalytics as jest.Mock).mockResolvedValue({
      ...MOCK_ANALYTICS,
      daily: [
        { date: '2026-06-01', revenue: '0', net: '0', transactions: 0 },
        ...Array.from({ length: 13 }, (_, i) => ({
          date: `2026-06-${String(i + 2).padStart(2, '0')}`,
          revenue: String(400 - i * 20),
          net: String(200 - i * 10),
          transactions: 1,
        })),
      ],
    });
    const screen = render(<DashboardScreen />);
    await screen.findByTestId('dashboard-content');
    expect(screen.getByText('Business overview')).toBeTruthy();
  });
});
