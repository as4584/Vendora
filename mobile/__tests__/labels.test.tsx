/** Labels list: tap one to see its label, or pick several by photo and print them together. */
import React from 'react';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import * as FileSystem from 'expo-file-system/legacy';
import * as Print from 'expo-print';
import * as apiMock from '../services/api';
import LabelsScreen from '../app/(tabs)/inventory/labels';
import { itemIdFromScan } from '../utils/labels';
import { replaceSession } from '../services/session';

jest.mock('@react-native-async-storage/async-storage', () => ({
  __esModule: true,
  default: { getItem: jest.fn(async () => null), setItem: jest.fn(async () => undefined), removeItem: jest.fn(async () => undefined) },
}));
const mockPush = jest.fn();
jest.mock('expo-router', () => ({
  useFocusEffect: (cb: () => void) => require('react').useEffect(cb, [cb]),
  useRouter: () => ({ push: mockPush }),
}));
jest.mock('expo-print', () => ({ printAsync: jest.fn(async () => undefined) }));
jest.mock('expo-file-system/legacy', () => ({
  cacheDirectory: 'cache/', downloadAsync: jest.fn(async (_u: string, uri: string) => ({ uri, status: 200 })),
}));
jest.mock('../services/scanInventory', () => ({ refreshScanIndex: jest.fn(async () => true) }));
jest.mock('../services/api', () => ({
  API_BASE_URL: 'https://api.test/api/v1',
  listItems: jest.fn(),
  getToken: jest.fn(async () => 'tok'),
}));

const api = apiMock as jest.Mocked<typeof apiMock>;
const A = { id: 'a', name: 'Jordan 4', size: '10', expected_sell_price: '250.00', quantity: 2, custom_attributes: {} } as any;
const B = { id: 'b', name: 'Dunk Low', size: null, expected_sell_price: null, quantity: 1, custom_attributes: {} } as any;
const page = (items: unknown[], pages = 1) => ({ items, total: items.length, page: 1, per_page: 50, pages }) as any;

async function ready() {
  const screen = render(<LabelsScreen />);
  await screen.findByLabelText('Label for Jordan 4');
  return screen;
}

describe('label QR parsing', () => {
  it('reads only Resqlo label codes', () => {
    expect(itemIdFromScan(' resqlo:item:1b2c3d4e-0000-1111 ')).toBe('1b2c3d4e-0000-1111');
    expect(itemIdFromScan('RESQLO:ITEM:ABCDEF12')).toBe('ABCDEF12');
    expect(itemIdFromScan('resqlo:item:not an id!')).toBeNull();
    expect(itemIdFromScan('012345678905')).toBeNull();
  });
});

describe('labels list', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    replaceSession('seller');
    api.listItems.mockResolvedValue(page([A, B]));
  });

  it('tapping one opens its label', async () => {
    const screen = await ready();
    expect(screen.getByText('Size 10 · $250.00 · 2 in stock')).toBeTruthy();
    fireEvent.press(screen.getByLabelText('Label for Dunk Low'));
    expect(mockPush).toHaveBeenCalledWith({ pathname: '/inventory/label', params: { id: 'b' } });
  });

  it('picks several and prints a label for every one in stock, or one each', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByText('Pick several'));
    expect(screen.getByText('Nothing picked yet')).toBeTruthy();
    fireEvent.press(screen.getByLabelText('Label for Jordan 4'));
    fireEvent.press(screen.getByLabelText('Label for Dunk Low'));
    fireEvent.press(screen.getByLabelText('Label for Dunk Low'));
    fireEvent.press(screen.getByLabelText('Label for Dunk Low'));
    expect(mockPush).not.toHaveBeenCalled();
    await act(async () => { fireEvent.press(screen.getByText('Print labels for 2 items')); });
    const url = new URL((FileSystem.downloadAsync as jest.Mock).mock.calls[0][0]);
    expect(Object.fromEntries(url.searchParams)).toMatchObject({ ids: 'a,b', style: 'label', per_unit: 'true', w: '2', h: '1' });
    expect(Print.printAsync).toHaveBeenCalled();
    expect(screen.getByText('Your labels are ready.')).toBeTruthy();
    fireEvent.press(screen.getByLabelText('A label for every one in stock'));
    await act(async () => { fireEvent.press(screen.getByText('Print labels for 2 items')); });
    expect(new URL((FileSystem.downloadAsync as jest.Mock).mock.calls[1][0]).searchParams.get('per_unit')).toBe('false');
    (FileSystem.downloadAsync as jest.Mock).mockResolvedValueOnce({ uri: 'x', status: 422 });
    await act(async () => { fireEvent.press(screen.getByText('Print labels for 2 items')); });
    expect(screen.getByText('That is more labels than fit in one print. Print fewer at a time.')).toBeTruthy();
    fireEvent.press(screen.getByText('Cancel'));
    expect(screen.queryByText(/Print labels for/)).toBeNull();
  });

  it('searches, shows more, and handles errors and empty results', async () => {
    api.listItems.mockResolvedValueOnce(page([A], 2));
    const screen = await ready();
    api.listItems.mockResolvedValueOnce(page([A, B]));
    await act(async () => { fireEvent.press(screen.getByText('Show more')); });
    expect(api.listItems).toHaveBeenLastCalledWith({ perPage: 50, page: 2, availableOnly: true });
    expect(screen.getByLabelText('Label for Dunk Low')).toBeTruthy();

    api.listItems.mockRejectedValueOnce(new Error('down'));
    fireEvent.changeText(screen.getByLabelText('Search items to label'), 'dunk');
    fireEvent.press(await screen.findByText('Could not load. Try again'));
    await waitFor(() => expect(api.listItems).toHaveBeenLastCalledWith({ perPage: 50, page: 1, availableOnly: true, q: 'dunk' }));
    api.listItems.mockResolvedValueOnce(page([]));
    fireEvent.changeText(screen.getByLabelText('Search items to label'), 'zzz');
    expect(await screen.findByText('No items in stock match.')).toBeTruthy();
  });
});
