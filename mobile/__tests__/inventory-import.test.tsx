import React from 'react';
import { Alert, Platform } from 'react-native';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import * as DocumentPicker from 'expo-document-picker';
import * as apiMock from '../services/api';
import InventoryImportScreen from '../app/(tabs)/inventory/import';

jest.mock('@react-native-async-storage/async-storage', () => ({
  __esModule: true,
  default: {
    getItem: jest.fn(async () => null),
    setItem: jest.fn(async () => undefined),
    removeItem: jest.fn(async () => undefined),
  },
}));

const mockPush = jest.fn();
const mockReplace = jest.fn();
jest.mock('expo-router', () => ({ useRouter: () => ({ replace: mockReplace, push: mockPush }) }));

jest.mock('expo-document-picker', () => ({
  getDocumentAsync: jest.fn(),
}));

jest.mock('../services/api', () => ({
  previewInventoryImport: jest.fn(),
  previewInventoryImportChunked: jest.fn(),
  commitInventoryImport: jest.fn(),
  previewInventoryImportFromLink: jest.fn(),
  updateInventoryImportRow: jest.fn(),
}));

describe('InventoryImportScreen', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (apiMock.previewInventoryImportFromLink as jest.Mock).mockReset();
    (apiMock.commitInventoryImport as jest.Mock).mockReset();
    jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it('previews a chosen csv file and shows the import summary', async () => {
    (DocumentPicker.getDocumentAsync as jest.Mock).mockResolvedValue({
      canceled: false,
      assets: [{ name: 'inventory.csv', uri: 'file:///tmp/inventory.csv', mimeType: 'text/csv' }],
    });
    (apiMock.previewInventoryImport as jest.Mock).mockResolvedValue({
      job_id: 'job-1',
      filename: 'inventory.csv',
      status: 'previewed',
      total_rows: 2,
      rows_to_create: 1,
      rows_to_update: 1,
      rows_errored: 0,
      rows: [
        { row_number: 1, action: 'create', match_key: null, match_value: null, error_message: null, mapped_data: { name: 'Jordan 1' } },
        { row_number: 2, action: 'update', match_key: 'sku', match_value: 'J1-001', error_message: null, mapped_data: { name: 'Yeezy 350' } },
      ],
    });

    const screen = render(<InventoryImportScreen />);

    await act(async () => {
      fireEvent.press(screen.getByText('Choose CSV or Excel File'));
    });

    await waitFor(() => {
      expect(screen.getByText('Review import')).toBeTruthy();
      expect(screen.getByText('Selected: inventory.csv')).toBeTruthy();
      expect(screen.getByText('2 items · 1 update')).toBeTruthy();
      expect(screen.getByText('New item')).toBeTruthy();
      expect(screen.getByText('Updates existing')).toBeTruthy();
      expect(screen.getByText('Add or update 2 items')).toBeTruthy();
    });
  });

  it('says what happens to the counts, changes first, and follows edits', async () => {
    const line = (n: number, note?: string, extra = {}) => ({
      id: `r${n}`, row_number: n, action: 'update', match_key: 'sku', match_value: 'x', error_message: null,
      mapped_data: { name: `Shoe ${n}`, size: '9', quantity: 0, ...(note ? { _note: note } : {}), ...extra },
    });
    const change = "Sheet says 2, app says 0. We'll change the app to 2.";
    const rows = [
      ...[1, 2, 3, 4, 5].map((n) => line(n, "Sheet still says 2, app says 0. We'll keep 0.")),
      line(6, change),
      line(7),
      line(8, 'Marked sold, so none in stock.', { _gone: 'sold' }),
    ];
    (apiMock.previewInventoryImportFromLink as jest.Mock).mockResolvedValue({ job_id: 'job-9', filename: 'a.csv', status: 'previewed', total_rows: 8, rows });
    (apiMock.updateInventoryImportRow as jest.Mock).mockResolvedValue({ ...rows[5], action: 'skip' });
    const screen = render(<InventoryImportScreen />);
    fireEvent.changeText(screen.getByLabelText('Spreadsheet link'), 'https://docs.google.com/spreadsheets/d/x');
    await act(async () => { fireEvent.press(screen.getByText('Check this sheet')); });
    expect(screen.getByText('Check these counts')).toBeTruthy();
    expect(screen.getByText('Shoe 6, size 9')).toBeTruthy();
    expect(screen.getByText(change)).toBeTruthy();
    expect(screen.queryByText('Marked sold, so none in stock.')).toBeNull();
    fireEvent.press(screen.getByText('Show all 7'));
    expect(screen.getByText('Marked sold, so none in stock.')).toBeTruthy();
    expect(screen.getByText('Sold')).toBeTruthy();
    await act(async () => { fireEvent.press(screen.getByLabelText('Remove Shoe 6')); });
    expect(screen.queryByText(change)).toBeNull();
  });

  it('commits a previewed import job', async () => {
    (DocumentPicker.getDocumentAsync as jest.Mock).mockResolvedValue({
      canceled: false,
      assets: [{ name: 'inventory.csv', uri: 'file:///tmp/inventory.csv', mimeType: 'text/csv' }],
    });
    (apiMock.previewInventoryImport as jest.Mock).mockResolvedValue({
      job_id: 'job-22',
      filename: 'inventory.csv',
      status: 'previewed',
      total_rows: 1,
      rows_to_create: 1,
      rows_to_update: 0,
      rows_errored: 0,
      rows: [
        { row_number: 1, action: 'create', match_key: null, match_value: null, error_message: null, mapped_data: { name: 'Jordan 1' } },
      ],
    });
    (apiMock.commitInventoryImport as jest.Mock).mockResolvedValue({
      status: 'committed',
      rows_created: 1,
      rows_updated: 0,
      rows_skipped: 0,
      rows_errored: 0,
    });

    const screen = render(<InventoryImportScreen />);

    await act(async () => {
      fireEvent.press(screen.getByText('Choose CSV or Excel File'));
    });

    await waitFor(() => {
      expect(screen.getByText('Add 1 item to inventory')).toBeTruthy();
    });

    await act(async () => {
      fireEvent.press(screen.getByText('Add 1 item to inventory'));
    });

    expect(apiMock.commitInventoryImport).toHaveBeenCalledWith('job-22');
    expect(screen.getByText('1 item added')).toBeTruthy();
    expect(screen.getByText(/^1 new, 0 updated\. We’re looking up prices now/)).toBeTruthy();
    fireEvent.press(screen.getByText('See my inventory'));
    expect(mockReplace).toHaveBeenCalledWith('/inventory');
    expect(screen.queryByText('Review import')).toBeNull();
  });

  it('checks a link, shows photo progress and waits for review before adding the items', async () => {
    let finish: (value: unknown) => void = () => undefined;
    (apiMock.previewInventoryImportFromLink as jest.Mock).mockImplementationOnce((_url, onPhotos) => {
      onPhotos(2, 5);
      return new Promise((resolve) => { finish = resolve; });
    });
    (apiMock.commitInventoryImport as jest.Mock).mockResolvedValueOnce({
      status: 'committed', rows_created: 1, rows_updated: 0, rows_skipped: 0, rows_errored: 0,
    });
    const screen = render(<InventoryImportScreen />);
    const url = 'https://docs.google.com/spreadsheets/d/example/edit?gid=0#gid=0';
    fireEvent.changeText(screen.getByLabelText('Spreadsheet link'), ` ${url} `);
    fireEvent.press(screen.getByText('Check this sheet'));
    expect(apiMock.previewInventoryImportFromLink).toHaveBeenCalledWith(url, expect.any(Function));
    expect(screen.getByText('Reading photos 2 of 5...')).toBeTruthy();
    await act(async () => {
      finish({
        job_id: 'link-job', filename: 'stock.xlsx', status: 'previewed', total_rows: 1,
        rows_to_create: 1, rows_to_update: 0, rows_errored: 0,
        rows: [{ id: 'r1', row_number: 2, action: 'create', mapped_data: { name: 'Pebble Lantern' } }],
      });
    });
    expect(screen.getByTestId('import-review')).toBeTruthy();
    expect(screen.getByLabelText('Edit Pebble Lantern')).toBeTruthy();
    expect(screen.queryByText('Reading photos 2 of 5...')).toBeNull();
    expect(apiMock.commitInventoryImport).not.toHaveBeenCalled();
    await act(async () => fireEvent.press(screen.getByText('Add 1 item to inventory')));
    expect(apiMock.commitInventoryImport).toHaveBeenCalledWith('link-job');
    expect(screen.getByText('1 item added')).toBeTruthy();
    expect(screen.queryByTestId('import-review')).toBeNull();
    fireEvent.press(screen.getByText('Add prices (optional)'));
    expect(mockPush).toHaveBeenCalledWith('/inventory/add-costs?field=price');
  });

  it('ignores a canceled picker and reports preview failures', async () => {
    (DocumentPicker.getDocumentAsync as jest.Mock).mockResolvedValueOnce({ canceled: true });
    const screen = render(<InventoryImportScreen />);
    fireEvent.press(screen.getByText('Choose CSV or Excel File'));
    await waitFor(() => expect(DocumentPicker.getDocumentAsync).toHaveBeenCalled());
    expect(apiMock.previewInventoryImport).not.toHaveBeenCalled();

    (DocumentPicker.getDocumentAsync as jest.Mock).mockResolvedValueOnce({
      canceled: false,
      assets: [{ name: 'bad.csv', uri: 'file:///bad.csv' }],
    });
    (apiMock.previewInventoryImport as jest.Mock).mockRejectedValueOnce(new Error('invalid sheet'));
    fireEvent.press(screen.getByText('Choose CSV or Excel File'));
    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith('Import preview failed', 'invalid sheet'),
    );
  });

  it('loads browser-selected files as blobs before previewing', async () => {
    const originalPlatform = Platform.OS;
    Object.defineProperty(Platform, 'OS', { configurable: true, value: 'web' });
    const fetchSpy = jest.spyOn(global, 'fetch').mockResolvedValue({
      blob: jest.fn().mockResolvedValue(new Blob(['name\nJordan'], { type: 'text/csv' })),
    } as unknown as Response);
    (DocumentPicker.getDocumentAsync as jest.Mock).mockResolvedValue({
      canceled: false,
      assets: [{ name: 'browser.csv', uri: 'blob:browser', mimeType: 'text/csv' }],
    });
    (apiMock.previewInventoryImport as jest.Mock).mockResolvedValue({
      job_id: 'web-job',
      filename: 'browser.csv',
      status: 'previewed',
      total_rows: 0,
      rows_to_create: 0,
      rows_to_update: 0,
      rows_errored: 0,
      rows: [],
    });
    try {
      const screen = render(<InventoryImportScreen />);
      fireEvent.press(screen.getByText('Choose CSV or Excel File'));
      await waitFor(() => expect(fetchSpy).toHaveBeenCalledWith('blob:browser'));
      expect(apiMock.previewInventoryImport).toHaveBeenCalledWith(expect.any(FormData));
    } finally {
      fetchSpy.mockRestore();
      Object.defineProperty(Platform, 'OS', { configurable: true, value: originalPlatform });
    }
  });

  it('sends files over the direct limit in chunks and shows progress', async () => {
    (DocumentPicker.getDocumentAsync as jest.Mock).mockResolvedValue({
      canceled: false,
      assets: [{ name: 'huge.xlsx', uri: 'file:///huge.xlsx', size: 200 * 1024 * 1024 }],
    });
    let finish: (value: unknown) => void = () => undefined;
    let photos: (done: number, total: number) => void = () => undefined;
    let upload: (f: number) => void = () => undefined;
    (apiMock.previewInventoryImportChunked as jest.Mock).mockImplementation(
      (_file, _read, onProgress: (f: number) => void, onPhotos: (d: number, t: number) => void) => {
        upload = onProgress;
        photos = onPhotos;
        onProgress(0.5);
        return new Promise((resolve) => { finish = resolve; });
      },
    );
    const screen = render(<InventoryImportScreen />);
    fireEvent.press(screen.getByText('Choose CSV or Excel File'));
    expect(await screen.findByText('Uploading 50%...')).toBeTruthy();
    act(() => upload(1));
    expect(screen.getByText('Preparing Preview...')).toBeTruthy();
    act(() => photos(1200, 4000));
    expect(screen.getByText(`Reading photos ${(1200).toLocaleString()} of ${(4000).toLocaleString()}...`)).toBeTruthy();
    expect(apiMock.previewInventoryImport).not.toHaveBeenCalled();
    expect((apiMock.previewInventoryImportChunked as jest.Mock).mock.calls[0][0]).toEqual({
      uri: 'file:///huge.xlsx', name: 'huge.xlsx', size: 200 * 1024 * 1024,
    });
    await act(async () => {
      finish({ job_id: 'big', filename: 'huge.xlsx', status: 'previewed', total_rows: 0,
        rows_to_create: 0, rows_to_update: 0, rows_errored: 0, rows: [] });
    });
    expect(await screen.findByText('Choose CSV or Excel File')).toBeTruthy();
  });

  it('sends every Excel file through the background path, even a small one', async () => {
    (DocumentPicker.getDocumentAsync as jest.Mock).mockResolvedValue({
      canceled: false,
      assets: [{ name: 'Stock.XLSX', uri: 'file:///s.xlsx', size: 2048 }],
    });
    (apiMock.previewInventoryImportChunked as jest.Mock).mockResolvedValue({
      job_id: 'small', filename: 'Stock.XLSX', status: 'previewed', total_rows: 0,
      rows_to_create: 0, rows_to_update: 0, rows_errored: 0, rows: [],
    });
    const screen = render(<InventoryImportScreen />);
    fireEvent.press(screen.getByText('Choose CSV or Excel File'));
    await waitFor(() => expect(apiMock.previewInventoryImportChunked).toHaveBeenCalled());
    expect(apiMock.previewInventoryImport).not.toHaveBeenCalled();
  });

  it('reports commit failures after a successful preview', async () => {
    (DocumentPicker.getDocumentAsync as jest.Mock).mockResolvedValue({
      canceled: false,
      assets: [{ name: 'inventory.csv', uri: 'file:///inventory.csv', mimeType: 'text/csv' }],
    });
    (apiMock.previewInventoryImport as jest.Mock).mockResolvedValue({
      job_id: 'job-fail',
      filename: null,
      status: 'previewed',
      total_rows: 1,
      rows_to_create: 0,
      rows_to_update: 0,
      rows_errored: 1,
      rows: [
        {
          row_number: 1,
          action: 'error',
          error_message: 'Name missing',
          mapped_data: null,
          match_value: null,
        },
        { id: 'r2', row_number: 2, action: 'create', error_message: null, mapped_data: { name: 'Samba' }, match_value: null },
      ],
    });
    (apiMock.commitInventoryImport as jest.Mock).mockRejectedValueOnce(new Error('commit rejected'));
    const screen = render(<InventoryImportScreen />);
    fireEvent.press(screen.getByText('Choose CSV or Excel File'));
    await screen.findByText('Add 1 item to inventory');
    expect(screen.getByText('2 items · 1 needs your help')).toBeTruthy();
    fireEvent.press(screen.getByText('Add 1 item to inventory'));
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Import failed', 'commit rejected'));
    expect(screen.getByText(/Name missing/)).toBeTruthy();
  });

  it('offers one link check and validates an empty link before starting a job', () => {
    const screen = render(<InventoryImportScreen />);
    expect(screen.queryByText('Preview Link')).toBeNull();
    expect(screen.queryByText('Import Link')).toBeNull();
    fireEvent.changeText(screen.getByLabelText('Spreadsheet link'), '   ');
    fireEvent.press(screen.getByText('Check this sheet'));
    expect(Alert.alert).toHaveBeenCalledWith(
      'Spreadsheet link required',
      'Paste a read-only Google Sheets, CSV, or XLSX link first.',
    );
    expect(apiMock.previewInventoryImportFromLink).not.toHaveBeenCalled();
  });

  it('reports a link preview failure without offering to commit', async () => {
    (apiMock.previewInventoryImportFromLink as jest.Mock).mockRejectedValueOnce(new Error('Link unavailable'));
    const screen = render(<InventoryImportScreen />);
    fireEvent.changeText(screen.getByLabelText('Spreadsheet link'), 'https://example.com/items.xlsx');
    fireEvent.press(screen.getByText('Check this sheet'));
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith(expect.any(String), 'Link unavailable'));
    expect(screen.queryByTestId('import-review')).toBeNull();
    expect(apiMock.commitInventoryImport).not.toHaveBeenCalled();
  });
});
