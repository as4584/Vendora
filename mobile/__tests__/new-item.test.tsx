/** New Item: a photo and four questions, already answered where the scan could. */
import React from 'react';
import { act, fireEvent, render } from '@testing-library/react-native';
import NewItemScreen from '../app/(tabs)/inventory/new';
import * as apiMock from '../services/api';
import { setNewItem } from '../services/newItem';
import { replaceSession } from '../services/session';
import { photoError, takeItemPhoto } from '../utils/takePhoto';
import * as ImagePicker from 'expo-image-picker';
import { Platform } from 'react-native';

const mockPush = jest.fn();
const mockFocus: { run?: () => void } = {};
jest.mock('expo-router', () => ({
  useFocusEffect: (cb: () => void) => { mockFocus.run = cb; require('react').useEffect(cb, [cb]); },
  useRouter: () => ({ push: mockPush }),
}));
jest.mock('expo-camera', () => ({ useCameraPermissions: () => [null, jest.fn()], CameraView: () => null }));
jest.mock('expo-image-picker', () => ({ requestCameraPermissionsAsync: jest.fn(async () => ({ granted: true })), launchCameraAsync: jest.fn(), launchImageLibraryAsync: jest.fn() }));
jest.mock('../services/scanInventory', () => ({ refreshScanIndex: jest.fn(async () => true) }));
const mockRemember = jest.fn(async () => undefined);
const mockRead = jest.fn(async () => ({}));
jest.mock('../services/smartScan', () => ({ rememberScan: (...a: unknown[]) => (mockRemember as jest.Mock)(...a), isLabelReaderAvailable: () => true, readLabel: () => mockRead() }));
jest.mock('../components/UnknownBarcodeSheet', () => {
  const { Text } = require('react-native');
  return { UnknownBarcodeSheet: (p: any) => p.code ? <><Text onPress={() => p.onLinked({ id: 'mine' })}>link</Text><Text onPress={() => p.onMakeRule('S')}>rule</Text><Text onPress={p.onAddNew}>new</Text><Text onPress={p.onClose}>close</Text></> : null };
});
jest.mock('../services/api', () => ({ createItem: jest.fn(), uploadItemPhotos: jest.fn(async () => ({})), listItems: jest.fn(async () => ({ items: [] })) }));
const api = apiMock as jest.Mocked<typeof apiMock>;
const press = (n: Parameters<typeof fireEvent.press>[0]) => act(async () => { fireEvent.press(n); });
const wait = () => act(async () => { await new Promise(r => setTimeout(r, 400)); });

beforeEach(() => { jest.clearAllMocks(); replaceSession('me'); Platform.OS = 'ios'; api.createItem.mockResolvedValue({ id: 'n1' } as any); });

test('a scanned box is filled in; Save & Print goes to its label', async () => {
  setNewItem({ upc: '049', photo: 'data:p', fields: { name: 'Dunk Low', brand: 'Nike', color: 'Black', size: '10', style_code: 'DD1391', category: 'sneakers' } });
  const s = render(<NewItemScreen />);
  await wait();
  expect(s.getByLabelText('Brand').props.value).toBe('Nike');
  fireEvent.changeText(s.getByLabelText('Selling price'), 'abc');
  await press(s.getByText('Save & Print'));
  expect(s.getByText('The price should be a number, like 45 or 45.50.')).toBeTruthy();
  fireEvent.changeText(s.getByLabelText('Selling price'), '$1,250');
  fireEvent.press(s.getByLabelText('Increase this item'));
  await press(s.getByText('Save & Print'));
  expect(api.createItem).toHaveBeenCalledWith(expect.objectContaining({
    name: 'Dunk Low', color: 'Black', size: '10', upc: '049', sku: 'DD1391', category: 'sneakers', expected_sell_price: '1250', quantity: 2, custom_attributes: { brand: 'Nike' },
  }));
  expect(api.uploadItemPhotos).toHaveBeenCalledWith('n1', 'data:p', null);
  expect(mockRemember).toHaveBeenCalled();
  expect(mockPush).toHaveBeenCalledWith({ pathname: '/inventory/label', params: { id: 'n1', lines: '[[null,2]]' } });
  act(() => mockFocus.run!()); // back here later: an empty form, not the last item again
  expect(s.getByLabelText('What is it?').props.value).toBe('');
});

test('taking the photo reads what it can and never overwrites what was typed', async () => {
  setNewItem({});
  const s = render(<NewItemScreen />);
  await press(s.getByText('Save Without Printing'));
  expect(s.getByText('Give it a name first.')).toBeTruthy();
  fireEvent.changeText(s.getByLabelText('What is it?'), 'My tee');
  (ImagePicker.launchCameraAsync as jest.Mock).mockResolvedValueOnce({ canceled: true })
    .mockResolvedValueOnce({ canceled: false, assets: [{ uri: 'file:///a', base64: 'QQ==' }] });
  (mockRead as jest.Mock).mockResolvedValueOnce({ name: 'WRONG', size: 'L' });
  await press(s.getByLabelText('Take its photo'));
  await press(s.getByLabelText('Take its photo'));
  expect(s.getByLabelText('What is it?').props.value).toBe('My tee');
  expect(s.getByLabelText('Size').props.value).toBe('L');
  (ImagePicker.requestCameraPermissionsAsync as jest.Mock).mockResolvedValueOnce({ granted: false });
  await press(s.getByLabelText('Change the photo'));
  expect(s.getByText('Allow the camera in Settings to take a photo.')).toBeTruthy();
  api.createItem.mockRejectedValueOnce(new Error('Free tier is limited to 25 items.'));
  await press(s.getByText('Save Without Printing'));
  expect(s.getByText('Free tier is limited to 25 items.')).toBeTruthy();
  await press(s.getByText('Save Without Printing'));
  expect(s.getByText('My tee is in your inventory.')).toBeTruthy();
  fireEvent.press(s.getByText('Scan the next one'));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/inventory/scan', params: { new: expect.any(String) } });
});

test('something you already have is pointed out instead of made twice', async () => {
  api.listItems.mockResolvedValue({ items: [{ id: 'd', name: 'Dunk  low!', color: null, quantity: 3, custom_attributes: {} }] } as any);
  setNewItem({ upc: 'S1', fields: { name: 'dunk low', size: '9' } });
  const s = render(<NewItemScreen />);
  await wait();
  fireEvent.press(s.getByLabelText('Add to the Dunk  low! you have'));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/inventory/restock', params: { id: 'd', size: '9' } });
  fireEvent.press(s.getByText("It's something I have"));
  fireEvent.press(s.getByText('close'));
  fireEvent.press(s.getByText("It's something I have"));
  fireEvent.press(s.getByText('new'));
  fireEvent.press(s.getByText("It's something I have"));
  fireEvent.press(s.getByText('link'));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/inventory/restock', params: { id: 'mine' } });
  fireEvent.press(s.getByText("It's something I have"));
  fireEvent.press(s.getByText('rule'));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/settings/barcode-rules', params: { sample: 'S' } });
  fireEvent.press(s.getByText('Add cost, notes and more'));
  expect(mockPush).toHaveBeenLastCalledWith({ pathname: '/inventory/add', params: { upc: 'S1' } });
});

test('photos from the web, unreadable photos, and another account', async () => {
  Platform.OS = 'web';
  (ImagePicker.launchImageLibraryAsync as jest.Mock).mockResolvedValueOnce({ canceled: false, assets: [{ uri: 'blob:x' }] });
  mockRead.mockRejectedValueOnce(new Error('blurry'));
  expect(await takeItemPhoto()).toEqual({ photo: 'blob:x', fields: {} });
  expect(photoError(null)).toBe('Could not take the photo. Try again.');
  setNewItem({ upc: 'SECRET' });
  replaceSession('someone-else');
  const s = render(<NewItemScreen />);
  expect(s.queryByText('SECRET')).toBeNull();
});
