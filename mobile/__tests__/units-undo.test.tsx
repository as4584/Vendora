/** Numbered units, undoing a delivery, and bringing a deleted item back. */
import React from 'react';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import UnitsScreen from '../app/(tabs)/inventory/units';
import DeletedScreen from '../app/(tabs)/inventory/deleted';
import { StockHistory } from '../components/StockHistory';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({
  useFocusEffect: (cb: () => void) => require('react').useEffect(cb, [cb]),
  useLocalSearchParams: () => ({ id: 'shoe' }),
  useRouter: () => ({ push: mockPush }),
}));
jest.mock('expo-print', () => ({}));
jest.mock('expo-file-system/legacy', () => ({}));
jest.mock('expo-camera', () => ({ useCameraPermissions: () => [null, jest.fn()], CameraView: () => null }));
jest.mock('../utils/fileActions', () => ({}));
jest.mock('@react-native-async-storage/async-storage', () => ({ __esModule: true, default: { getItem: jest.fn(async () => null), setItem: jest.fn() } }));
jest.mock('../services/scanInventory', () => ({ refreshScanIndex: jest.fn(async () => true) }));
const mockRequest = jest.fn();
jest.mock('../services/api', () => ({ API_BASE_URL: 'x', getToken: jest.fn(), request: (...a: unknown[]) => mockRequest(...a) }));

const unit = (code: string, extra = {}) => ({
  code, size: '11', status: 'in_stock', received_at: '2026-12-01T15:00:00Z', left_at: null, assumed: false,
  maker_serial: null, sold_for: null, customer: null, ...extra,
});
const ITEM = { item_id: 'shoe', name: 'Harbor Runner', on: true, units: [
  unit('RSN-000003'), unit('RSN-000002', { received_at: '2026-11-02T15:00:00Z' }),
  unit('RSN-000001', { status: 'sold', left_at: '2026-12-05T15:00:00Z', sold_for: '179.00', customer: 'Sam', assumed: true }),
  unit('RSN-000004', { status: 'removed', size: null }),
] };
const body = () => { const [path, init] = mockRequest.mock.calls.at(-1)!; return [init.method, path, JSON.parse(init.body ?? 'null')]; };
const press = (node: Parameters<typeof fireEvent.press>[0]) => act(async () => { fireEvent.press(node); });

beforeEach(() => { jest.clearAllMocks(); mockRequest.mockResolvedValue(ITEM); });

test('each one shows when it came in, and can be printed, given a serial, or marked gone and put back', async () => {
  const s = render(<UnitsScreen />);
  expect(await s.findByText('RSN-000003  ·  11')).toBeTruthy();
  expect(s.getByText(/Came in Nov 2/)).toBeTruthy();
  expect(s.getByText(/Came in Dec 1/)).toBeTruthy();
  await press(s.getByLabelText('RSN-000002, In stock'));
  await press(s.getByText('Print its sticker'));
  expect(mockPush).toHaveBeenCalledWith({ pathname: '/inventory/label', params: { id: 'shoe', unit: 'RSN-000002' } });
  fireEvent.changeText(s.getByLabelText("Maker's serial or IMEI"), ' 3569 ');
  mockRequest.mockRejectedValueOnce(new Error('Another one in stock already has that serial number.'));
  await press(s.getByText('Save'));
  expect(body()).toEqual(['PATCH', '/inventory/shoe/units/RSN-000002', { maker_serial: '3569' }]);
  expect(s.getByText('Another one in stock already has that serial number.')).toBeTruthy();
  await press(s.getByText("It's gone or was a mistake"));
  expect(body()).toEqual(['PATCH', '/inventory/shoe/units/RSN-000002', { here: false }]);
  await press(s.getByText('Sold'));
  expect(s.getByText(/Sold Dec 5.* for \$179\.00 to Sam/)).toBeTruthy();
  expect(s.getByText('Not scanned, so we picked the oldest one')).toBeTruthy();
  await press(s.getByText('Gone'));
  await press(s.getByLabelText('RSN-000004, Gone'));
  await press(s.getByText('Put it back in stock'));
  expect(body()).toEqual(['PATCH', '/inventory/shoe/units/RSN-000004', { here: true }]);
  await press(s.getByLabelText('RSN-000004, Gone'));
  mockRequest.mockResolvedValueOnce({ ...ITEM, on: false, units: [] });
  await act(async () => { fireEvent(s.getByLabelText('A number for every single one'), 'valueChange', false); });
  expect(body()).toEqual(['PUT', '/inventory/shoe/units', { on: false }]);
  expect(s.queryByText('In stock')).toBeNull();
});

test('units that cannot load say so and try again', async () => {
  mockRequest.mockRejectedValueOnce(new Error('Network request failed'));
  const s = render(<UnitsScreen />);
  await press(await s.findByText('Try again'));
  expect(await s.findByText('RSN-000003  ·  11')).toBeTruthy();
});

test('every delivery has its own Undo, and undoing can be undone', async () => {
  const row = (id: string, undone_at: string | null = null, sizes = true) => ({ id, created_at: '2026-12-20T18:05:00Z', quantity: 3, undone_at,
    lines: sizes ? [{ size: '10', quantity: 2 }, { size: '11', quantity: 1 }] : [{ size: '', quantity: 3 }] });
  mockRequest.mockResolvedValue([row('a'), row('b', null, false), row('c'), row('d')]);
  const changed = jest.fn();
  const s = render(<StockHistory itemId="shoe" version="1" onChanged={changed} />);
  expect((await s.findAllByText(/2 of 10, 1 of 11 · Dec 20/)).length).toBe(2);
  await press(s.getByText('Show all 4'));
  mockRequest.mockResolvedValueOnce([row('a', '2026-12-21T00:00:00Z'), row('b')]);
  await press(s.getAllByText('Undo')[0]);
  expect(body()).toEqual(['PUT', '/inventory/shoe/restocks/a', { undone: true }]);
  expect(changed).toHaveBeenCalledTimes(1);
  mockRequest.mockRejectedValueOnce(new Error('RSN-000009 was already sold on Dec 20.'));
  await press(s.getByText('Put back'));
  expect(body()).toEqual(['PUT', '/inventory/shoe/restocks/a', { undone: false }]);
  expect(s.getByText('RSN-000009 was already sold on Dec 20.')).toBeTruthy();
});

test('no deliveries, or no signal: nothing to show', async () => {
  mockRequest.mockResolvedValueOnce([]).mockRejectedValueOnce(new Error('offline'));
  const s = render(<StockHistory itemId="shoe" version="1" onChanged={jest.fn()} />);
  await act(async () => {});
  s.rerender(<StockHistory itemId="shoe" version="2" onChanged={jest.fn()} />);
  await act(async () => {});
  expect(s.toJSON()).toBeNull();
});

test('a deleted item comes back with one tap', async () => {
  const gone = { id: 'gone', name: 'Dunk Low', quantity: 2, expected_sell_price: '90.00', custom_attributes: {} };
  mockRequest.mockResolvedValueOnce([gone, { ...gone, id: 'g2', name: 'Other' }]);
  const s = render(<DeletedScreen />);
  await s.findByText('Dunk Low');
  mockRequest.mockRejectedValueOnce(new Error('Free tier is limited to 25 items.'));
  await press(s.getByLabelText('Bring back Dunk Low'));
  expect(s.getByText('Free tier is limited to 25 items.')).toBeTruthy();
  await press(s.getByLabelText('Bring back Dunk Low'));
  expect(mockRequest).toHaveBeenLastCalledWith('/inventory/gone/restore', { method: 'POST' });
  expect(s.getByText('Dunk Low is back in your inventory.')).toBeTruthy();
  expect(s.queryByLabelText('Bring back Dunk Low')).toBeNull();
  s.unmount();
  mockRequest.mockRejectedValueOnce(new Error('Could not load.'));
  const t = render(<DeletedScreen />);
  await waitFor(() => expect(t.getByText('Could not load.')).toBeTruthy());
});
