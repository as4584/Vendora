/** Print Label: what you see is what prints, only what came in is counted, choices are remembered. */
import React from 'react';
import { Platform } from 'react-native';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import * as Print from 'expo-print';
import * as FileSystem from 'expo-file-system/legacy';
import AsyncStorage from '@react-native-async-storage/async-storage';
import LabelScreen from '../app/(tabs)/inventory/label';
import { replaceSession } from '../services/session';
import { downloadAndShareRemote } from '../utils/fileActions';

jest.mock('@react-native-async-storage/async-storage', () => {
  const store: Record<string, string> = {};
  return {
    __esModule: true,
    default: {
      getItem: jest.fn(async (k: string) => store[k] ?? null),
      setItem: jest.fn(async (k: string, v: string) => { store[k] = v; }),
      removeItem: jest.fn(async (k: string) => { delete store[k]; }),
      clear: () => { for (const k of Object.keys(store)) delete store[k]; },
    },
  };
});
let mockParams: Record<string, string> = {};
const mockPush = jest.fn();
jest.mock('expo-router', () => ({
  useFocusEffect: (cb: () => void) => require('react').useEffect(cb, [cb]),
  useLocalSearchParams: () => mockParams,
  useRouter: () => ({ push: mockPush }),
}));
jest.mock('expo-print', () => ({ printAsync: jest.fn(async () => undefined), selectPrinterAsync: jest.fn() }));
jest.mock('expo-file-system/legacy', () => ({
  cacheDirectory: 'cache/', downloadAsync: jest.fn(async (_u: string, uri: string) => ({ uri, status: 200 })),
}));
jest.mock('../utils/fileActions', () => ({ downloadAndShareRemote: jest.fn(async () => undefined) }));
jest.mock('../services/scanInventory', () => ({ refreshScanIndex: jest.fn(async () => true) }));
jest.mock('expo-camera', () => ({ useCameraPermissions: () => [{ granted: true }, jest.fn()], CameraView: () => null }));
const mockRequest = jest.fn();
jest.mock('../services/api', () => ({
  API_BASE_URL: 'https://api.test/api/v1',
  getToken: jest.fn(async () => 'tok'),
  request: (...args: unknown[]) => mockRequest(...args),
}));

const SHOE = {
  item_id: 'shoe', name: 'Harbor Runner', color: 'Navy', size: null, price: '179.00', quantity: 5, sized: true,
  variants: [
    { size: '10', quantity: 2, identifier: 'HR-10', codes: [] },
    { size: '11', quantity: 3, identifier: 'HR-11', codes: [] },
  ],
};
const drawing = (code: string) => ({
  width: 2.25, height: 1.25, code,
  ops: [{ x: 0.1, y: 0.2, w: 1, text: 'Harbor Runner', size: 10, bold: true }, { x: 0.1, y: 0.9, w: 0.02, h: 0.2 }],
});
const download = FileSystem.downloadAsync as jest.Mock;
const lastUrl = () => new URL(download.mock.calls.at(-1)[0]);

function serve(item = SHOE) {
  mockRequest.mockImplementation(async (path: string, init?: { method?: string; body?: string }) => {
    if (path.endsWith('/variants')) return item;
    if (path.includes('/labels/preview')) {
      const q = new URL(`https://x${path}`).searchParams;
      return drawing(q.get('unit') ?? item.variants.find(v => (v.size ?? '') === q.get('size'))!.identifier);
    }
    if (init?.method === 'PUT') {
      const body = JSON.parse(init.body!);
      return { ...item, variants: item.variants.map(v => v.size === body.size ? { ...v, identifier: body.code } : v) };
    }
    throw new Error(`unexpected ${path}`);
  });
}

/** Every drawing on screen has arrived: the big label and one per sticker. */
async function settle(screen: ReturnType<typeof render>) {
  await act(async () => { await new Promise(r => setTimeout(r, 200)); });
  await waitFor(() => expect(screen.getAllByLabelText('Label: Harbor Runner').length).toBe(7));
}
async function open(params: Record<string, string>) {
  mockParams = params;
  const screen = render(<LabelScreen />);
  await screen.findByTestId('label-preview');
  await settle(screen);
  return screen;
}

beforeEach(() => {
  jest.clearAllMocks();
  (AsyncStorage as unknown as { clear: () => void }).clear();
  replaceSession('seller');
  Platform.OS = 'ios';
  serve();
});

test('after a restock, only the new units are counted, and it prints exactly those', async () => {
  const screen = await open({ id: 'shoe', lines: JSON.stringify([['11', 2], ['nope', 4]]) });
  expect(screen.getByLabelText('How many labels for 11').props.value).toBe('2');
  expect(screen.getByLabelText('How many labels for 10').props.value).toBe('0');
  expect(screen.getByTestId('label-code').props.children).toBe('HR-11');
  expect(screen.getByTestId('label-preview').props.accessibilityLabel).toBe('Label: Harbor Runner');
  await act(async () => { fireEvent.press(screen.getByTestId('print-labels')); });
  const url = lastUrl();
  expect(url.pathname).toBe('/api/v1/inventory/shoe/labels.pdf');
  expect(url.searchParams.getAll('size')).toEqual(['11']);
  expect(url.searchParams.getAll('copies')).toEqual(['2']);
  expect(url.searchParams.getAll('show')).toEqual(['name', 'variant', 'price', 'code']);
  expect(download.mock.calls[0][2]).toEqual({ headers: { Authorization: 'Bearer tok' } });
  expect(Print.printAsync).toHaveBeenCalledWith({ uri: 'cache/resqlo-labels.pdf' });
  expect(screen.getByText('2 labels sent to the printer')).toBeTruthy();
  fireEvent.press(screen.getByText('Done'));
  expect(mockPush).toHaveBeenCalledWith({ pathname: '/inventory/[id]', params: { id: 'shoe' } });
});

test('a reprint starts at one label of the scanned size, and nothing prints at zero', async () => {
  const screen = await open({ id: 'shoe', size: '10' });
  expect(screen.getByLabelText('How many labels for 10').props.value).toBe('1');
  fireEvent.press(screen.getByLabelText('Fewer labels for 10'));
  expect(screen.getByText('Pick how many')).toBeTruthy();
  expect(screen.getByTestId('print-labels').props.accessibilityState.disabled).toBe(true);
  fireEvent.press(screen.getByText('One for each of the 5 in stock'));
  expect(screen.getByText('Print 5 labels')).toBeTruthy();
  fireEvent.changeText(screen.getByLabelText('How many labels for 11'), '700');
  expect(screen.getByText('One print holds up to 600 labels. Print the rest after.')).toBeTruthy();
  await settle(screen);
});

test('stickers, what shows and the printer are remembered for next time', async () => {
  (Print.selectPrinterAsync as jest.Mock).mockResolvedValueOnce({ name: 'Rollo Wireless', url: 'ipp://rollo' });
  let screen = await open({ id: 'shoe', size: '10' });
  await act(async () => { fireEvent.press(screen.getByLabelText('Medium stickers, 2¼" x 1¼"')); });
  fireEvent.press(screen.getByLabelText('Show price on the label'));
  await act(async () => { fireEvent.press(screen.getByLabelText('Choose a printer')); });
  expect(screen.getByText('Rollo Wireless')).toBeTruthy();
  screen.unmount();

  screen = await open({ id: 'shoe', size: '10' });
  expect(screen.getByLabelText('Medium stickers, 2¼" x 1¼"').props.accessibilityState.selected).toBe(true);
  expect(screen.getByLabelText('Show price on the label').props.accessibilityState.checked).toBe(false);
  await act(async () => { fireEvent.press(screen.getByTestId('print-labels')); });
  expect(lastUrl().searchParams.get('w')).toBe('2.25');
  expect(lastUrl().searchParams.getAll('show')).toEqual(['name', 'variant', 'code']);
  expect(Print.printAsync).toHaveBeenCalledWith({ uri: 'cache/resqlo-labels.pdf', printerUrl: 'ipp://rollo' });
});

test('another sticker size is typed in inches and checked', async () => {
  const screen = await open({ id: 'shoe', size: '10' });
  await act(async () => { fireEvent.press(screen.getByLabelText('Another size stickers, Type it in')); });
  await act(async () => { fireEvent.changeText(screen.getByLabelText('Inches across'), '9'); });
  expect(screen.getByText('Use 0.75 to 6 inches.')).toBeTruthy();
  expect(screen.getByTestId('print-labels').props.accessibilityState.disabled).toBe(true);
  await act(async () => { fireEvent.changeText(screen.getByLabelText('Inches across'), '4'); });
  await act(async () => { fireEvent.changeText(screen.getByLabelText('Inches tall'), '2,5'); });
  await act(async () => { fireEvent.press(screen.getByTestId('print-labels')); });
  expect([lastUrl().searchParams.get('w'), lastUrl().searchParams.get('h')]).toEqual(['4', '2.5']);
});

test('a full page of stickers, and sending the file to another app', async () => {
  const screen = await open({ id: 'shoe', size: '10' });
  await act(async () => { fireEvent.press(screen.getByLabelText('Full page stickers, 30 on a page')); });
  await act(async () => { fireEvent.press(screen.getByLabelText('Save as a file or send to a printer app')); });
  const url = new URL((downloadAndShareRemote as jest.Mock).mock.calls[0][0]);
  expect(url.searchParams.get('sheet')).toBe('true');
  expect((downloadAndShareRemote as jest.Mock).mock.calls[0][4](422)).toMatch(/more labels than fit/);
});

test('closing the print screen is not an error, and a broken printer says what to do', async () => {
  const screen = await open({ id: 'shoe', size: '10' });
  (Print.printAsync as jest.Mock).mockRejectedValueOnce(new Error('Printing did not complete'));
  await act(async () => { fireEvent.press(screen.getByTestId('print-labels')); });
  expect(screen.queryByText(/sent to the printer/)).toBeNull();
  expect(screen.queryByText(/Could not print/)).toBeNull();
  (Print.printAsync as jest.Mock).mockRejectedValueOnce(new Error(''));
  await act(async () => { fireEvent.press(screen.getByTestId('print-labels')); });
  expect(screen.getByText('Could not print. Check the printer is on, then try again.')).toBeTruthy();
  download.mockResolvedValueOnce({ uri: 'x', status: 500 });
  await act(async () => { fireEvent.press(screen.getByTestId('print-labels')); });
  expect(screen.getByText('Could not make the labels (500).')).toBeTruthy();
});

test('tapping a size shows its own label; changing the code keeps the old one scanning', async () => {
  const screen = await open({ id: 'shoe', size: '10' });
  await act(async () => { fireEvent.press(screen.getByLabelText('Show label for 11')); });
  await settle(screen);
  expect(screen.getByTestId('label-code').props.children).toBe('HR-11');
  fireEvent.press(screen.getByLabelText('Change the code'));
  fireEvent.changeText(screen.getByLabelText('Your code'), '0049000028911');
  await act(async () => { fireEvent.press(screen.getByText('Use this code')); });
  expect(mockRequest).toHaveBeenCalledWith('/inventory/shoe/identifier',
    { method: 'PUT', body: JSON.stringify({ size: '11', code: '0049000028911' }) });
  expect(screen.getByTestId('label-code').props.children).toBe('0049000028911');
  await settle(screen);
});

test('one item without sizes, on the web, with a bad link', async () => {
  Platform.OS = 'web';
  serve({ ...SHOE, size: '9', sized: false, quantity: 1, variants: [{ size: null, quantity: 1, identifier: 'ONE', codes: [] }] } as never);
  const screen = await open({ id: 'shoe', lines: 'not json' });
  expect(screen.getByLabelText('How many labels').props.value).toBe('1');
  expect(screen.queryByLabelText('Choose a printer')).toBeNull();
  expect(screen.queryByText(/One for each/)).toBeNull();
  await act(async () => { fireEvent.press(screen.getByTestId('print-labels')); });
  expect(downloadAndShareRemote).toHaveBeenCalled();
  expect(screen.getByText('1 label ready to print')).toBeTruthy();
});

test('numbered items: one sticker each, and a single one can be reprinted', async () => {
  serve({ ...SHOE, track_units: true } as never);
  let screen = await open({ id: 'shoe', size: '10' });
  fireEvent.changeText(screen.getByLabelText('How many labels for 10'), '9');
  expect(screen.getByLabelText('How many labels for 10').props.value).toBe('2'); // only 2 exist
  expect(screen.getByText('Every sticker gets its own number, newest first.')).toBeTruthy();
  screen.unmount();
  screen = await open({ id: 'shoe', unit: 'RSN-000007' });
  expect(screen.queryByText('How many?')).toBeNull();
  await act(async () => { fireEvent.press(screen.getByText('Print 1 label')); });
  expect(lastUrl().searchParams.getAll('unit')).toEqual(['RSN-000007']);
  expect(lastUrl().searchParams.has('copies')).toBe(false);
});

test('says so plainly when the label cannot load, and tries again', async () => {
  mockRequest.mockRejectedValueOnce(new Error('Network request failed'));
  mockParams = { id: 'shoe' };
  const screen = render(<LabelScreen />);
  fireEvent.press(await screen.findByText('Try again'));
  await screen.findByTestId('label-preview');
  await settle(screen);
});
