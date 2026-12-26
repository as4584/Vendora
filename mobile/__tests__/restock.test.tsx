/** Add Stock: several sizes at once, codes kept, then labels for only what came in. */
import React from 'react';
import { act, fireEvent, render } from '@testing-library/react-native';
import RestockScreen from '../app/(tabs)/inventory/restock';
import { refreshScanIndex } from '../services/scanInventory';

let mockParams: Record<string, string> = {};
const mockPush = jest.fn();
jest.mock('expo-router', () => ({
  useFocusEffect: (cb: () => void) => require('react').useEffect(cb, [cb]),
  useLocalSearchParams: () => mockParams,
  useRouter: () => ({ push: mockPush }),
}));
jest.mock('expo-camera', () => ({ useCameraPermissions: () => [{ granted: true }, jest.fn()], CameraView: () => null }));
jest.mock('../services/scanInventory', () => ({ refreshScanIndex: jest.fn(async () => true) }));
const mockRequest = jest.fn();
jest.mock('../services/api', () => ({
  API_BASE_URL: 'https://api.test/api/v1',
  getItem: jest.fn(async () => ({ id: 'shoe', name: 'Harbor Runner', photo_front_url: null, photo_back_url: null, custom_attributes: {} })),
  request: (...args: unknown[]) => mockRequest(...args),
}));

const SHOE = {
  item_id: 'shoe', name: 'Harbor Runner', color: 'Navy', size: null, price: '179.00', quantity: 3, sized: true,
  variants: [{ size: '10', quantity: 1, identifier: 'HR-10', codes: [] }, { size: '11', quantity: 2, identifier: 'HR-11', codes: [] }],
};
const PLAIN = { ...SHOE, size: null, sized: false, quantity: 4, variants: [{ size: null, quantity: 4, identifier: 'ONE', codes: [] }] };

const undone: unknown[] = [];
let sent: { client_request_id: string; lines: unknown[]; current_size?: string }[] = [];
function serve(item: typeof SHOE, fail?: Error) {
  sent = [];
  mockRequest.mockImplementation(async (path: string, init?: { body?: string }) => {
    if (path.endsWith('/variants')) return item;
    const body = JSON.parse(init!.body!);
    if (path.endsWith('/restocks/r1')) { undone.push(body); if (undone.length === 1) throw new Error('Try later'); return []; }
    sent.push(body);
    if (fail) throw fail;
    const added = body.lines.reduce((n: number, l: { quantity: number }) => n + l.quantity, 0);
    return { ...item, quantity: item.quantity + added, added, duplicate: false, restock_id: 'r1' };
  });
}
async function open(item: typeof SHOE, params: Record<string, string> = {}) {
  serve(item);
  mockParams = { id: 'shoe', ...params };
  const screen = render(<RestockScreen />);
  await screen.findByText('How many came in?');
  return screen;
}

beforeEach(() => jest.clearAllMocks());

test('several sizes and a new one at once, then Save & Print opens labels for only those', async () => {
  const screen = await open(SHOE);
  expect(screen.getByTestId('save-print').props.accessibilityState.disabled).toBe(true);
  fireEvent.press(screen.getByLabelText('More of 10'));
  fireEvent.press(screen.getByLabelText('More of 10'));
  fireEvent.changeText(screen.getByLabelText('How many of 11'), '3');
  expect(screen.getByText('1 now, then 3')).toBeTruthy();
  fireEvent.changeText(screen.getByLabelText('New size'), ' 12 ');
  fireEvent.press(screen.getByText('Add size'));
  expect(screen.getByText('New size')).toBeTruthy();
  fireEvent.changeText(screen.getByLabelText('New size'), '11');
  fireEvent.press(screen.getByText('Add size'));
  expect(screen.getByText('Size 11 is already in the list above.')).toBeTruthy();
  fireEvent.changeText(screen.getByLabelText('New size'), '');
  expect(screen.getByText('Adding 6')).toBeTruthy();
  expect(screen.getByText('9 in stock after')).toBeTruthy();

  fireEvent.press(screen.getByText('Has a barcode?'));
  fireEvent.changeText(screen.getByLabelText('Your code'), '0049000028911');
  await act(async () => { fireEvent.press(screen.getByText('Use this code')); });
  expect(screen.getByText('0049000028911')).toBeTruthy();

  await act(async () => { fireEvent.press(screen.getByText('Save & Print 6 labels')); });
  expect(sent).toHaveLength(1);
  expect(sent[0].lines).toEqual([
    { size: '10', quantity: 2 }, { size: '11', quantity: 3 }, { size: '12', quantity: 1, identifier: '0049000028911' },
  ]);
  expect(refreshScanIndex).toHaveBeenCalled();
  expect(mockPush).toHaveBeenCalledWith({
    pathname: '/inventory/label', params: { id: 'shoe', lines: JSON.stringify([['10', 2], ['11', 3], ['12', 1]]) },
  });
});

test('Save Without Printing shows what changed, and labels can still be printed after', async () => {
  const screen = await open(SHOE, { size: '11' });
  expect(screen.getByLabelText('How many of 11').props.value).toBe('1');
  await act(async () => { fireEvent.press(screen.getByTestId('save-only')); });
  expect(screen.getByText('1 added')).toBeTruthy();
  expect(screen.getByText(/4 in stock now/)).toBeTruthy();
  fireEvent.press(screen.getByText('Print 1 label'));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/inventory/label', params: { id: 'shoe', lines: JSON.stringify([['11', 1]]) } });
  fireEvent.press(screen.getByText('Done'));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/inventory/[id]', params: { id: 'shoe' } });
});

test('added the wrong thing: Undo right there', async () => {
  const screen = await open(SHOE, { size: '11' });
  await act(async () => { fireEvent.press(screen.getByTestId('save-only')); });
  await act(async () => { fireEvent.press(screen.getByText('Undo, take the 1 back out')); });
  expect(screen.getByText('Try later')).toBeTruthy();
  await act(async () => { fireEvent.press(screen.getByText('Undo, take the 1 back out')); });
  expect(undone).toEqual([{ undone: true }, { undone: true }]);
  expect(await screen.findByText('How many came in?')).toBeTruthy();
});

test('a failed save keeps everything and retries with the same request, so nothing is added twice', async () => {
  const screen = await open(SHOE);
  serve(SHOE, new Error('Network request failed'));
  fireEvent.press(screen.getByLabelText('More of 10'));
  await act(async () => { fireEvent.press(screen.getByTestId('save-only')); });
  expect(screen.getByText("Can't reach Resqlo right now. Check your connection and try again.")).toBeTruthy();
  expect(screen.getByLabelText('How many of 10').props.value).toBe('1');
  await act(async () => { fireEvent.press(screen.getByTestId('save-only')); });
  expect(sent.map(b => b.client_request_id)).toEqual([sent[0].client_request_id, sent[0].client_request_id]);
});

test('an item without sizes: more of the same, or a first extra size that asks about the old ones', async () => {
  let screen = await open(PLAIN);
  fireEvent.press(screen.getByLabelText('More of this item'));
  await act(async () => { fireEvent.press(screen.getByTestId('save-only')); });
  expect(sent[0]).toMatchObject({ lines: [{ size: null, quantity: 1 }] });
  expect(sent[0].current_size).toBeUndefined();
  screen.unmount();

  screen = await open(PLAIN);
  fireEvent.changeText(screen.getByLabelText('New size'), 'L');
  fireEvent.press(screen.getByText('Add size'));
  await act(async () => { fireEvent.press(screen.getByTestId('save-only')); });
  expect(screen.getByText('Type the size of the ones you already had.')).toBeTruthy();
  fireEvent.changeText(screen.getByLabelText('Size you already had'), 'l');
  await act(async () => { fireEvent.press(screen.getByTestId('save-only')); });
  expect(screen.getByText('l is the new size. Type the size of the ones you already had.')).toBeTruthy();
  fireEvent.changeText(screen.getByLabelText('Size you already had'), 'M');
  await act(async () => { fireEvent.press(screen.getByTestId('save-only')); });
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ lines: [{ size: 'L', quantity: 1 }], current_size: 'M' });
});

test('another color starts a new item filled in from this one', async () => {
  const screen = await open(SHOE);
  fireEvent.press(screen.getByText('It came in another color'));
  expect(mockPush).toHaveBeenCalledWith({ pathname: '/inventory/add', params: { like: 'shoe' } });
});

test('says so plainly when the item cannot load', async () => {
  mockParams = { id: 'shoe' };
  serve(SHOE);
  mockRequest.mockRejectedValueOnce(new Error('Network request failed'));
  const screen = render(<RestockScreen />);
  fireEvent.press(await screen.findByText('Try again'));
  await screen.findByText('How many came in?');
});
