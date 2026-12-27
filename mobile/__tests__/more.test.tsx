import { features } from '../config/features';
import { replaceSession } from '../services/session';
import React from 'react';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import * as apiMock from '../services/api';
import MoreScreen from '../app/(tabs)/more';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush }),
}));
jest.mock('../services/api', () => ({ isCatalogAdmin: jest.fn(async () => false) }));

describe('MoreScreen', () => {
  beforeEach(() => jest.clearAllMocks());

  it('lists every secondary destination and routes on tap', async () => {
    const screen = render(<MoreScreen />);
    await act(async () => {});
    // Everything is on the page at once, each tool one time.
    for (const tool of features) {
      if (tool.id === 'admin') continue;
      fireEvent.press(screen.getByLabelText(tool.label));
      expect(mockPush).toHaveBeenLastCalledWith(tool.route);
    }
    expect(screen.queryByText('Catalog Admin')).toBeNull();
    expect(mockPush.mock.calls).toEqual(
      expect.arrayContaining([['/inventory/invoices'], ['/settings'], ['/inventory/import'],
        ['/inventory/sale'], ['/inventory/scan'], ['/inventory/locations']]),
    );
  });
  it('finds and pins a tool by keyword', async () => {
    replaceSession('pin-test');
    const screen = render(<MoreScreen />);
    await waitFor(() => expect(screen.getByLabelText('Add to Home: Labels')).toBeEnabled());
    fireEvent.changeText(screen.getByPlaceholderText('Find a tool'), 'print');
    expect(screen.queryByText('Invoices')).toBeNull();
    fireEvent.press(await screen.findByLabelText('Add to Home: Labels'));
    fireEvent.press(screen.getByLabelText('Remove from Home: Labels'));
    expect(screen.getByLabelText('Add to Home: Labels')).toBeTruthy();
  });

  it('shows Catalog Admin only to catalog admins', async () => {
    (apiMock.isCatalogAdmin as jest.Mock).mockResolvedValueOnce(true);
    const screen = render(<MoreScreen />);
      fireEvent.press(await screen.findByText('Catalog Admin'));
    expect(mockPush).toHaveBeenCalledWith('/settings/catalog-admin');
    (apiMock.isCatalogAdmin as jest.Mock).mockResolvedValueOnce(true);
    render(<MoreScreen />).unmount();
  });
});
