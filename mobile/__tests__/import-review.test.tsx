import React from 'react';
import { Alert } from 'react-native';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import * as apiMock from '../services/api';
import ImportReview from '../components/ImportReview';
import {
  commitLabel,
  draftFromRow,
  draftToPayload,
  reviewCounts,
  reviewSummary,
  rowToItem,
  validateDraft,
} from '../utils/importReview';

jest.mock('../services/api', () => ({
  updateInventoryImportRow: jest.fn(),
  getInventoryImportPreview: jest.fn(),
}));

const row = (over: Partial<apiMock.ImportPreviewRow>): apiMock.ImportPreviewRow => ({
  id: 'r1',
  row_number: 1,
  action: 'create',
  inventory_item_id: null,
  mapped_data: { name: 'Jordan 4', sku: 'J4', quantity: 2, buy_price: 100, expected_sell_price: 150, size: '10' },
  match_key: null,
  match_value: null,
  error_message: null,
  ...over,
});

const preview = (rows: apiMock.ImportPreviewRow[]): apiMock.InventoryImportPreview => ({
  job_id: 'job-1',
  status: 'previewed',
  filename: 'show.csv',
  detected_mapping: {},
  rows,
  total_rows: rows.length,
  rows_to_create: 0,
  rows_to_update: 0,
  rows_to_skip: 0,
  rows_errored: 0,
});

describe('import review helpers', () => {
  it('sends unambiguous buy and sell prices from the sheet editor', () => {
    const draft = { name: 'River kite', buy_price: '12,50', expected_sell_price: '1.250,50' };
    expect(validateDraft(draft)).toEqual({});
    expect(draftToPayload(draft)).toMatchObject({ buy_price: '12.5', expected_sell_price: '1250.5' });
  });

  it.each(['1,2,50', '1,25.00', '1.2.3', '12.3456', '1e2', '2 5', '1$0', '0,123'])('flags unclear money %s before saving', value => {
    expect(validateDraft({ name: 'River kite', buy_price: value }).buy_price).toMatch(/number/);
  });

  it('maps a row to an inventory-shaped item', () => {
    const item = rowToItem(row({}));
    expect(item).toMatchObject({ name: 'Jordan 4', sku: 'J4', quantity: 2, buy_price: '100', size: '10', source: 'spreadsheet', status: 'in_stock' });
    const bare = rowToItem(row({ id: null, row_number: 7, mapped_data: null }));
    expect(bare).toMatchObject({ id: 'row-7', name: 'No name yet', quantity: 1, sku: null });
  });

  it('validates like the importer', () => {
    expect(validateDraft({ name: '' })).toEqual({ name: 'Name is required.' });
    expect(validateDraft({ name: 'x', quantity: '2.5' }).quantity).toMatch(/whole/);
    expect(validateDraft({ name: 'x', quantity: '-1' }).quantity).toMatch(/negative/);
    expect(validateDraft({ name: 'x', buy_price: 'abc' }).buy_price).toMatch(/number/);
    expect(validateDraft({ name: 'x', buy_price: '$' }).buy_price).toMatch(/number/);
    expect(validateDraft({ name: 'x', expected_sell_price: '-3' }).expected_sell_price).toMatch(/negative/);
    expect(validateDraft({ name: 'x', buy_price: '$1,200.50', quantity: '3' })).toEqual({});
  });

  it('round-trips a draft and blanks become null', () => {
    const draft = draftFromRow(row({}));
    expect(draft.name).toBe('Jordan 4');
    expect(draft.notes).toBe('');
    const payload = draftToPayload({ ...draft, color: '  ' });
    expect(payload.color).toBeNull();
    expect(payload.quantity).toBe('2');
  });

  it('counts and labels', () => {
    const c = reviewCounts([
      row({ action: 'create' }), row({ action: 'update' }), row({ action: 'update' }),
      row({ action: 'error' }), row({ action: 'skip' }),
    ]);
    expect(c).toEqual({ items: 4, updates: 2, needsFix: 1, importable: 3, removed: 1 });
    expect(reviewSummary(c)).toBe('4 items · 2 updates · 1 needs your help');
    expect(commitLabel(c)).toBe('Add or update 3 items');
    expect(commitLabel(reviewCounts([row({ action: 'update' })]))).toBe('Update 1 item');
    const one = reviewCounts([row({}), row({ action: 'error' }), row({ action: 'error' })]);
    expect(reviewSummary(one)).toBe('3 items · 2 need your help');
    expect(commitLabel(one)).toBe('Add 1 item to inventory');
    expect(commitLabel(reviewCounts([]))).toBe('Nothing to add yet');
  });
});

describe('ImportReview', () => {
  const kites = ['Pine', 'Elm', 'Oak', 'Ash', 'Birch'].map((name, i) =>
    row({ id: 'k' + i, row_number: i + 1, mapped_data: { name: name + ' kite' } }));

  beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
  });
  afterEach(() => jest.restoreAllMocks());

  it('blocks both Add buttons until removal and undo each finish', async () => {
    let finish!: (result: apiMock.ImportPreviewRow) => void;
    const pending = () => new Promise<apiMock.ImportPreviewRow>(resolve => { finish = resolve; });
    (apiMock.updateInventoryImportRow as jest.Mock).mockImplementationOnce(pending).mockImplementationOnce(pending);
    const onCommit = jest.fn();
    const screen = render(<ImportReview preview={preview(kites)} committing={false} onCommit={onCommit} />);
    const tryAdding = () => {
      fireEvent.press(screen.getByTestId('import-commit-top'));
      fireEvent.press(screen.getByTestId('import-commit'));
      expect(onCommit).not.toHaveBeenCalled();
    };
    fireEvent.press(screen.getByLabelText('Remove Pine kite'));
    tryAdding();
    await act(async () => finish({ ...kites[0], action: 'skip' }));
    expect(screen.getByTestId('import-commit')).toBeEnabled();
    expect(screen.getByText('4 items')).toBeTruthy();
    fireEvent.press(screen.getByText('Undo'));
    tryAdding();
    await act(async () => finish(kites[0]));
    expect(screen.getByText('5 items')).toBeTruthy();
    fireEvent.press(screen.getByTestId('import-commit'));
    expect(onCommit).toHaveBeenCalledTimes(1);
  });

  it('checks the saved preview after lost removal and undo replies before showing counts', async () => {
    (apiMock.updateInventoryImportRow as jest.Mock).mockRejectedValueOnce(new Error('lost')).mockRejectedValueOnce(new Error('lost'));
    let finish!: (value: apiMock.InventoryImportPreview) => void;
    const read = jest.mocked(apiMock.getInventoryImportPreview);
    read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; })).mockResolvedValueOnce(preview(kites));
    const screen = render(<ImportReview preview={preview(kites)} committing={false} onCommit={jest.fn()} />);
    await act(async () => { fireEvent.press(screen.getByLabelText('Remove Pine kite')); });
    expect(read).toHaveBeenCalledWith('job-1');
    expect(screen.queryByTestId('import-review-summary')).toBeNull();
    expect(screen.queryByText(/^Add \d/)).toBeNull();
    await act(async () => finish(preview([{ ...kites[0], action: 'skip' }, ...kites.slice(1)])));
    expect(screen.getByText('4 items')).toBeTruthy();
    expect(screen.queryByLabelText('Review Pine kite')).toBeNull();
    await act(async () => { fireEvent.press(screen.getByText('Undo')); });
    expect(screen.getByText('5 items')).toBeTruthy();
    expect(screen.getByLabelText('Review Pine kite')).toBeTruthy();
    expect(Alert.alert).not.toHaveBeenCalled();
  });

  it('offers a preview retry without counts or Add if the saved row cannot be checked', async () => {
    (apiMock.updateInventoryImportRow as jest.Mock).mockRejectedValueOnce(new Error('lost'));
    jest.mocked(apiMock.getInventoryImportPreview).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(preview(kites));
    const screen = render(<ImportReview preview={preview(kites)} committing={false} onCommit={jest.fn()} />);
    await act(async () => { fireEvent.press(screen.getByLabelText('Remove Pine kite')); });
    expect(screen.queryByTestId('import-review-summary')).toBeNull();
    expect(screen.queryByTestId('import-commit')).toBeNull();
    expect(screen.getByText(/Pine kite/)).toBeTruthy();
    await act(async () => { fireEvent.press(screen.getByText('Check again')); });
    expect(screen.getByText('5 items')).toBeTruthy();
    expect(apiMock.updateInventoryImportRow).toHaveBeenCalledTimes(1);
  });

  it('renders rows as inventory cards with action badges and an error flag', () => {
    const screen = render(
      <ImportReview
        preview={preview([
          row({}),
          row({ id: 'r2', row_number: 2, action: 'update', mapped_data: { name: 'Dunk Low', sku: 'DD1' } }),
          row({ id: 'r3', row_number: 3, action: 'error', mapped_data: null, error_message: "This item has no name." }),
        ])}
        committing={false}
        onCommit={jest.fn()}
      />,
    );
    expect(screen.getByText('3 items · 1 update · 1 needs your help')).toBeTruthy();
    expect(screen.getByText('Jordan 4')).toBeTruthy();
    expect(screen.getByText('Updates existing')).toBeTruthy();
    expect(screen.getByText('Needs your help')).toBeTruthy();
    expect(screen.getByText("This item has no name. It's item 3 in your file.")).toBeTruthy();
    expect(screen.getByText('Add or update 2 items')).toBeTruthy();
    expect(screen.getByText('$150.00')).toBeTruthy();
  });

  it('removes a row server-side and undoes it', async () => {
    (apiMock.updateInventoryImportRow as jest.Mock)
      .mockResolvedValueOnce(row({ action: 'skip' }))
      .mockResolvedValueOnce(row({ action: 'create' }));
    const onRowsChange = jest.fn();
    const screen = render(
      <ImportReview preview={preview([row({}), row({ id: 'r2', row_number: 2, mapped_data: { name: 'Samba' } })])} committing={false} onCommit={jest.fn()} onRowsChange={onRowsChange} />,
    );
    await act(async () => { fireEvent.press(screen.getByLabelText('Remove Jordan 4')); });
    expect(apiMock.updateInventoryImportRow).toHaveBeenCalledWith('job-1', 'r1', { skip: true });
    expect(screen.queryByLabelText('Review Jordan 4')).toBeNull();
    expect(screen.getByText('Removed Jordan 4')).toBeTruthy();
    expect(screen.getByText('Add 1 item to inventory')).toBeTruthy();

    await act(async () => { fireEvent.press(screen.getByText('Undo')); });
    expect(apiMock.updateInventoryImportRow).toHaveBeenLastCalledWith('job-1', 'r1', { skip: false });
    expect(screen.getByText('Add 2 items to inventory')).toBeTruthy();
    expect(onRowsChange).toHaveBeenCalled();
  });

  it('rolls back a failed remove and a failed undo', async () => {
    (apiMock.updateInventoryImportRow as jest.Mock).mockRejectedValueOnce(new Error('offline'));
    jest.mocked(apiMock.getInventoryImportPreview)
      .mockResolvedValueOnce(preview([row({})])).mockResolvedValueOnce(preview([row({ action: 'skip' })]));
    const screen = render(<ImportReview preview={preview([row({})])} committing={false} onCommit={jest.fn()} />);
    await act(async () => { fireEvent.press(screen.getByLabelText('Remove Jordan 4')); });
    expect(Alert.alert).toHaveBeenCalledWith("Couldn't remove the row", 'offline');
    expect(screen.getByText('Jordan 4')).toBeTruthy();

    (apiMock.updateInventoryImportRow as jest.Mock)
      .mockResolvedValueOnce(row({ action: 'skip' }))
      .mockRejectedValueOnce(new Error('down'));
    await act(async () => { fireEvent.press(screen.getByLabelText('Remove Jordan 4')); });
    expect(screen.getByText('Every row was removed. Undo a removal or choose another file.')).toBeTruthy();
    await act(async () => { fireEvent.press(screen.getByText('Undo')); });
    expect(Alert.alert).toHaveBeenCalledWith("Couldn't restore the row", 'down');
    expect(screen.getByText('Nothing to add yet')).toBeTruthy();
  });

  it('edits a row with client validation, then saves through the API', async () => {
    (apiMock.updateInventoryImportRow as jest.Mock).mockResolvedValueOnce(
      row({ id: 'r3', row_number: 3, action: 'create', mapped_data: { name: 'Pokemon ETB', quantity: 3 } }),
    );
    const onCommit = jest.fn();
    const screen = render(
      <ImportReview
        preview={preview([row({ id: 'r3', row_number: 3, action: 'error', mapped_data: { sku: 'PKM' }, error_message: 'Name missing' })])}
        committing={false}
        onCommit={onCommit}
      />,
    );
    expect(screen.getByText('Nothing to add yet')).toBeTruthy();
    fireEvent.press(screen.getByLabelText('Fix No name yet'));
    expect(screen.getByText('Fix this item')).toBeTruthy();
    fireEvent.changeText(screen.getByLabelText('Quantity'), 'three');
    await act(async () => { fireEvent.press(screen.getByText('Save')); });
    expect(screen.getByText('Name is required.')).toBeTruthy();
    expect(screen.getByText('Use a whole number.')).toBeTruthy();
    expect(apiMock.updateInventoryImportRow).not.toHaveBeenCalled();

    fireEvent.changeText(screen.getByLabelText('Name'), 'Pokemon ETB');
    fireEvent.changeText(screen.getByLabelText('Quantity'), '3');
    await act(async () => { fireEvent.press(screen.getByText('Save')); });
    expect(apiMock.updateInventoryImportRow).toHaveBeenCalledWith('job-1', 'r3', {
      data: expect.objectContaining({ name: 'Pokemon ETB', quantity: '3', sku: 'PKM', color: null }),
    });
    await waitFor(() => expect(screen.queryByText('Fix this item')).toBeNull());
    expect(screen.getByText('New item')).toBeTruthy();
    fireEvent.press(screen.getByText('Add 1 item to inventory'));
    expect(onCommit).toHaveBeenCalled();
  });

  it('keeps the sheet open when the server still rejects the row, and reports save failures', async () => {
    (apiMock.updateInventoryImportRow as jest.Mock)
      .mockResolvedValueOnce(row({ action: 'error', error_message: "Column 'buy_price': bad" }))
      .mockRejectedValueOnce(new Error('timeout'));
    const screen = render(<ImportReview preview={preview([row({})])} committing={false} onCommit={jest.fn()} />);
    fireEvent.press(screen.getByLabelText('Edit Jordan 4'));
    await act(async () => { fireEvent.press(screen.getByText('Save')); });
    expect(screen.getByText("Column 'buy_price': bad")).toBeTruthy();
    expect(screen.getByText('Edit item')).toBeTruthy();
    await act(async () => { fireEvent.press(screen.getByText('Save')); });
    expect(Alert.alert).toHaveBeenCalledWith("Couldn't save the row", expect.stringMatching(/Can't reach Resqlo/));
    fireEvent.press(screen.getByText('Cancel'));
    await waitFor(() => expect(screen.queryByText('Edit item')).toBeNull());
  });

  it('opens the editor from a card tap and shows a busy commit', () => {
    const screen = render(<ImportReview preview={preview([row({})])} committing onCommit={jest.fn()} />);
    fireEvent.press(screen.getByTestId('import-row-1'));
    expect(screen.getByText('Edit item')).toBeTruthy();
  });
});

describe('a big import', () => {
  const many = [
    ...Array.from({ length: 60 }, (_, i) => row({ id: `r${i}`, row_number: i + 1, mapped_data: { name: `Item ${i + 1}`, quantity: 1 } })),
    row({ id: 'bad', row_number: 61, action: 'error', mapped_data: null, error_message: 'No product name.' }),
  ];

  it('shows what needs a fix first, a page at a time, with the add button on top', () => {
    const onCommit = jest.fn();
    const s = render(<ImportReview preview={preview(many)} committing={false} onCommit={onCommit} />);
    const ids = () => s.getAllByTestId(/^import-row-\d+$/).map((n) => n.props.testID);
    expect(ids()).toHaveLength(25);
    expect(ids()[0]).toBe('import-row-61');
    fireEvent.press(s.getByTestId('import-commit-top'));
    expect(onCommit).toHaveBeenCalledTimes(1);
    fireEvent.press(s.getByText('Show more (36 left)'));
    fireEvent.press(s.getByText('Show more (11 left)'));
    expect(ids()).toHaveLength(61);
    expect(s.queryByText(/Show more/)).toBeNull();
  });

  it('says up front what needs help, and the notice can be closed', () => {
    const where = 'This item has no name. You have 3 in stock (S 3). Look at cells F3 to G4 in the "PINE" tab.';
    const s = render(<ImportReview preview={preview([row({}), row({ id: 'e', row_number: 70, action: 'error', error_message: where, mapped_data: { quantity: 3, photo_front_url: 'data:image/png;base64,AA==', _variants: [{ size: 'S', quantity: 3 }] } })])} committing={false} onCommit={jest.fn()} />);
    expect(s.getByText('1 item needs your help')).toBeTruthy();
    fireEvent.press(s.getByLabelText('Close'));
    expect(s.queryByTestId('import-notice')).toBeNull();
    expect(s.getByText(where)).toBeTruthy(); // our own count (70) is never shown as if it were the sheet's row
    expect(s.queryByText(/70/)).toBeNull();
    expect(s.getByText('S (3)')).toBeTruthy();
    fireEvent.press(s.getByText('Fix'));
    expect(s.getByText('Fix this item')).toBeTruthy();
    expect(s.getAllByText(where)).toHaveLength(2);
    expect(s.getByLabelText('Photo from your sheet')).toBeTruthy();
  });

  it('counts what needs help, says the rest is fine, and leads to it', () => {
    const s = render(<ImportReview preview={preview([...many.slice(0, 5), many[60], row({ id: 'bad2', row_number: 62, action: 'error', mapped_data: null })])} committing={false} onCommit={jest.fn()} />);
    expect(s.getByText('2 items need your help')).toBeTruthy();
    expect(s.getByText(/The other 5 are ready to add/)).toBeTruthy();
    fireEvent.press(s.getByText('Show me the 2'));
    expect(s.queryByTestId('import-notice')).toBeNull();
    fireEvent.press(s.getAllByText('Fix')[0]);
    fireEvent.press(s.getByText('Cancel'));
    expect(s.queryByText('Fix this item')).toBeNull();
  });

  it('shows no notice when everything was read', () => {
    const s = render(<ImportReview preview={preview([row({})])} committing={false} onCommit={jest.fn()} />);
    expect(s.queryByTestId('import-notice')).toBeNull();
  });

  it('keeps a small import simple', () => {
    const s = render(<ImportReview preview={preview(many.slice(0, 2))} committing={false} onCommit={jest.fn()} />);
    expect(s.queryByTestId('import-commit-top')).toBeNull();
    expect(s.getByTestId('import-commit')).toBeTruthy();
  });
});
