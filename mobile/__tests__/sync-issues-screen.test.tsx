import React from 'react';
import { Alert } from 'react-native';
import { fireEvent, render } from '@testing-library/react-native';
import SyncIssuesScreen from '../app/sync-issues';
import { SyncStatusPill } from '../components/SyncStatusPill';
import * as offline from '../services/offline';

const mockPush = jest.fn();
const mockBack = jest.fn();
let mockNet = { online: true, pending: 0, failed: 0, lastSync: null as string | null };

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, back: mockBack }),
  useFocusEffect: (cb: () => void | (() => void)) => { const R = require('react'); R.useEffect(cb, []); },
}));
jest.mock('react-native-safe-area-context', () => ({ useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }) }));
jest.mock('../context/network', () => ({ useNetwork: () => mockNet }));
jest.mock('../services/offline', () => ({
  getFailedSyncs: jest.fn(async () => []),
  retryFailedSync: jest.fn(async () => undefined),
  dismissFailedSync: jest.fn(async () => undefined),
  subscribeSync: jest.fn(() => () => undefined),
}));

beforeEach(() => {
  jest.clearAllMocks();
  mockNet = { online: true, pending: 0, failed: 0, lastSync: null };
});

describe('SyncStatusPill', () => {
  it('shows all synced and opens the sync screen', () => {
    const screen = render(<SyncStatusPill />);
    fireEvent.press(screen.getByText('All synced'));
    expect(mockPush).toHaveBeenCalledWith('/sync-issues');
  });

  it('shows offline backlog and rejected changes', () => {
    mockNet = { ...mockNet, online: false, pending: 2 };
    expect(render(<SyncStatusPill />).getByText('Offline · 2 changes saved on this phone')).toBeTruthy();
    mockNet = { ...mockNet, failed: 1 };
    expect(render(<SyncStatusPill />).getByText("1 change didn't sync · Review")).toBeTruthy();
  });
});

describe('SyncIssuesScreen', () => {
  it('says nothing failed when the list is empty', async () => {
    const screen = render(<SyncIssuesScreen />);
    expect(await screen.findByText(/None\. Everything you/)).toBeTruthy();
    expect(screen.getByText(/Not synced yet on this phone/)).toBeTruthy();
    fireEvent.press(screen.getByText('Done'));
    expect(mockBack).toHaveBeenCalled();
  });

  it('shows what was in a rejected change, tries it again, and only removes it when asked twice', async () => {
    mockNet = { ...mockNet, failed: 1, lastSync: new Date().toISOString() };
    const now = new Date().toISOString();
    (offline.getFailedSyncs as jest.Mock).mockResolvedValue([
      { id: 'f1', kind: 'sale_order', message: 'Only 0 available', createdAt: now, failedAt: now, details: ['2 x Shirt, size M, $20.00', 'Paid: cash'], entry: {} },
      { id: 'old', kind: 'quick_sale', message: 'Item no longer exists', createdAt: now, failedAt: now },
    ]);
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    const screen = render(<SyncIssuesScreen />);
    expect(await screen.findByText('Only 0 available')).toBeTruthy();
    expect(screen.getByText('2 x Shirt, size M, $20.00')).toBeTruthy();
    expect(screen.getByText(/Last synced just now/)).toBeTruthy();
    // One saved by an older version has nothing to send again.
    fireEvent.press(screen.getByText('Try again'));
    expect(offline.retryFailedSync).toHaveBeenCalledWith('f1');
    fireEvent.press(screen.getAllByText('Remove')[1]);
    expect(offline.dismissFailedSync).not.toHaveBeenCalled();
    alert.mock.calls[0][2]![1].onPress!();
    expect(offline.dismissFailedSync).toHaveBeenCalledWith('f1');
  });
});
