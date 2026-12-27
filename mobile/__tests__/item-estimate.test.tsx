/** The item page for an unpriced item: use an estimate, correct it, or say which product it is. */
import React from 'react';
import { Alert } from 'react-native';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import * as apiMock from '../services/api';
import ItemDetailScreen from '../app/(tabs)/inventory/[id]';

const mockPush = jest.fn();
let mockFocus: () => void;
jest.mock('../components/StockHistory', () => ({ StockHistory: () => null }));
jest.mock('expo-router', () => ({
  useFocusEffect: (cb: () => void) => {
    mockFocus = cb;
    require('react').useEffect(cb, [cb]);
  },
  useLocalSearchParams: () => ({ id: 'a' }),
  useRouter: () => ({ back: jest.fn(), push: mockPush, replace: jest.fn() }),
  Stack: { Screen: () => null },
}));
jest.mock('expo-image-picker', () => ({ MediaTypeOptions: { Images: 'images' } }));
jest.mock('../services/api', () => ({
  getItem: jest.fn(),
  updateItem: jest.fn(),
  answerEstimate: jest.fn(),
  listItemBarcodes: jest.fn(async () => []),
  getResqloCode: jest.fn(async () => { throw new Error('offline'); }),
  getItemActivity: jest.fn(async () => []),
  listTransactions: jest.fn(async () => ({ items: [], total: 0 })),
  listInvoices: jest.fn(async () => ({ items: [], total: 0 })),
}));

const estimate = {
  value: '95.00', low: '87.00', high: '102.00', listing_count: 4, kind: 'store', checked_at: '2026-12-25T00:00:00Z',
  matched_title: 'Ninja Professional Blender BL610', matched_image: null,
};
const base = {
  id: 'a', name: 'ninja blendr', quantity: 3, status: 'in_stock', buy_price: null, expected_sell_price: null,
  created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
};
const options = [{ id: 'x', title: 'Ninja BL610', image_url: null, price: '95.00' }];

beforeEach(() => {
  jest.clearAllMocks();
  // clearAllMocks keeps queued one-time answers, which leaked into the next test.
  for (const call of ['getItem', 'updateItem', 'answerEstimate'] as const) (apiMock[call] as jest.Mock).mockReset();
});

it('shows what the estimate is based on, and unknown money as dashes', async () => {
  (apiMock.getItem as jest.Mock).mockResolvedValue({ ...base, estimate });
  const s = render(<ItemDetailScreen />);
  await s.findByText('Est. $87 to $102');
  s.getByText('What 4 stores charge for a new one');
  s.getByText('Based on: Ninja Professional Blender BL610');
  expect(s.queryByText('$0')).toBeNull();
  expect(s.queryByText('+$0')).toBeNull();
});

it('uses the estimate as the price only when tapped, and keeps it on failure', async () => {
  const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
  (apiMock.getItem as jest.Mock).mockResolvedValue({ ...base, estimate });
  (apiMock.updateItem as jest.Mock)
    .mockRejectedValueOnce(new Error('nope'))
    .mockResolvedValueOnce({ ...base, expected_sell_price: '95.00', estimate: null });
  const s = render(<ItemDetailScreen />);
  fireEvent.press(await s.findByText('Use $95 as my price'));
  await waitFor(() => expect(alert).toHaveBeenCalledWith('Could not save price', expect.any(String)));
  // The button stays locked until the failed save has finished.
  await waitFor(() => {
    fireEvent.press(s.getByText('Use $95 as my price'));
    expect(apiMock.updateItem).toHaveBeenCalledTimes(2);
  });
  await waitFor(() => expect(s.queryByText('Est. $87 to $102')).toBeNull());
  expect(apiMock.updateItem).toHaveBeenLastCalledWith('a', { expected_sell_price: '95.00' });
});

it('a wrong estimate disappears and suggests a better name', async () => {
  (apiMock.getItem as jest.Mock).mockResolvedValue({ ...base, estimate });
  (apiMock.answerEstimate as jest.Mock).mockResolvedValue({ ...base, estimate: null });
  const s = render(<ItemDetailScreen />);
  fireEvent.press(await s.findByText('Not this item?'));
  await s.findByText(/Add the brand and model/);
  expect(apiMock.answerEstimate).toHaveBeenCalledWith('a', null);
  fireEvent.press(s.getByText('Edit item'));
  expect(mockPush).toHaveBeenCalled();
});

it('asks which one it is, then shows the estimate for the answer', async () => {
  (apiMock.getItem as jest.Mock).mockResolvedValue({ ...base, estimate_options: options });
  (apiMock.answerEstimate as jest.Mock).mockResolvedValue({ ...base, estimate });
  const s = render(<ItemDetailScreen />);
  fireEvent.press(await s.findByLabelText('Ninja BL610, about $95'));
  await s.findByText('Est. $87 to $102');
  expect(s.queryByText(/Is this it/)).toBeNull();
});

it('reloads when the question is out of date', async () => {
  (apiMock.getItem as jest.Mock)
    .mockResolvedValueOnce({ ...base, estimate_options: options })
    .mockResolvedValue({ ...base, name: 'Renamed elsewhere' });
  (apiMock.answerEstimate as jest.Mock).mockRejectedValue(Object.assign(new Error('changed'), { status: 409 }));
  const s = render(<ItemDetailScreen />);
  fireEvent.press(await s.findByText('No, something else'));
  await s.findByText('Renamed elsewhere');
  expect(s.queryByText(/Is this it/)).toBeNull();
});

it('hides the old estimate while checking for a price saved in Edit', async () => {
  let finish!: () => void;
  const edited = { ...base, name: 'Moon lamp', expected_sell_price: '42.00' };
  (apiMock.getItem as jest.Mock)
    .mockResolvedValueOnce({ ...base, name: 'Moon lamp', estimate })
    .mockReturnValueOnce(new Promise(resolve => { finish = () => resolve(edited); }))
    .mockResolvedValue(edited);
  const s = render(<ItemDetailScreen />);
  await s.findByText('Use $95 as my price');
  fireEvent.press(s.getByText('Edit'));
  await act(async () => { mockFocus(); });
  expect(s.queryByText('Use $95 as my price')).toBeNull();
  await act(async () => { finish(); });
  expect(s.getByText('Moon lamp')).toBeTruthy();
  expect(s.queryByText('Use $95 as my price')).toBeNull();
});
