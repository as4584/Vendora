import AsyncStorage from '@react-native-async-storage/async-storage';
import * as Print from 'expo-print';
import { choosePrinter, loadLabelPrefs, saveLabelPrefs, stickerOf } from '../services/variants';
import { replaceSession } from '../services/session';

jest.mock('@react-native-async-storage/async-storage', () => {
  const store: Record<string, string> = {};
  return { __esModule: true, default: {
    getItem: jest.fn(async (k: string) => store[k] ?? null),
    setItem: jest.fn(async (k: string, v: string) => { store[k] = v; }),
  } };
});
jest.mock('expo-print', () => ({ selectPrinterAsync: jest.fn() }));
jest.mock('expo-file-system/legacy', () => ({}));
jest.mock('../utils/fileActions', () => ({}));
jest.mock('../services/scanInventory', () => ({ refreshScanIndex: jest.fn() }));
jest.mock('../services/api', () => ({ API_BASE_URL: 'x', request: jest.fn(), getToken: jest.fn() }));

beforeEach(() => replaceSession('seller'));

test('saved label choices are checked before use, and kept per account', async () => {
  expect(await loadLabelPrefs()).toEqual({ sticker: 'mini', w: 2, h: 1, parts: ['name', 'variant', 'price', 'code'] });
  await AsyncStorage.setItem('resqlo.labels.v1.seller', JSON.stringify({ sticker: 'nope', w: 99, h: 'x', parts: ['price', 'evil'] }));
  expect(await loadLabelPrefs()).toEqual({ sticker: 'mini', w: 2, h: 1, parts: ['price'] });
  await AsyncStorage.setItem('resqlo.labels.v1.seller', '{broken');
  expect((await loadLabelPrefs()).sticker).toBe('mini');
  await saveLabelPrefs({ sticker: 'custom', w: 4, h: 2, parts: [], printer: { name: 'Zebra', url: 'ipp://z' } });
  expect(stickerOf(await loadLabelPrefs())).toMatchObject({ id: 'custom', w: 4, h: 2, hint: '4" x 2"' });
  expect((await loadLabelPrefs()).printer?.name).toBe('Zebra');
  replaceSession('someone-else');
  expect((await loadLabelPrefs()).printer).toBeUndefined();
});

test('choosing a printer: picked, closed without picking, or failed', async () => {
  (Print.selectPrinterAsync as jest.Mock).mockResolvedValueOnce({ name: 'Rollo', url: 'ipp://r' })
    .mockRejectedValueOnce(new Error('Printer picker was cancelled')).mockRejectedValueOnce(new Error('broken'));
  expect(await choosePrinter()).toEqual({ name: 'Rollo', url: 'ipp://r' });
  expect(await choosePrinter()).toBeNull();
  await expect(choosePrinter()).rejects.toThrow('broken');
});
