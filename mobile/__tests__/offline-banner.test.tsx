import React from 'react';
import { fireEvent, render } from '@testing-library/react-native';
import { OfflineBanner } from '../components/OfflineBanner';

const mockPush = jest.fn();
let mockNet = { online: true, pending: 0, failed: 0 };
jest.mock('expo-router', () => ({ useRouter: () => ({ push: mockPush }) }));
jest.mock('react-native-safe-area-context', () => ({ useSafeAreaInsets: () => ({ top: 0 }) }));
jest.mock('../context/network', () => ({ useNetwork: () => mockNet }));

it('says what is waiting, and never offers to throw away what failed', () => {
  const screen = render(<OfflineBanner />);
  expect(screen.toJSON()).toBeNull();
  const now = (net: Partial<typeof mockNet>) => { mockNet = { online: true, pending: 0, failed: 0, ...net }; screen.rerender(<OfflineBanner />); };
  now({ online: false });
  expect(screen.getByText("Offline · changes will sync when you're back")).toBeTruthy();
  now({ online: false, pending: 2 });
  expect(screen.getByText('Offline · 2 changes queued')).toBeTruthy();
  now({ pending: 1 });
  expect(screen.getByText('Syncing 1 change…')).toBeTruthy();
  now({ failed: 1 });
  expect(screen.getByText(/1 offline change couldn't be saved/)).toBeTruthy();
  expect(screen.queryByText('Dismiss')).toBeNull();
  fireEvent.press(screen.getByText('Review'));
  expect(mockPush).toHaveBeenCalledWith('/sync-issues');
});
