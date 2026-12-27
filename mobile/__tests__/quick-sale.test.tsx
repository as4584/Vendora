import React from 'react';
import { Alert, Share } from 'react-native';
import { act, fireEvent, render, waitFor } from '@testing-library/react-native';
import * as apiMock from '../services/api';
import QuickSaleScreen from '../app/(tabs)/inventory/sale';
import { replaceSession } from '../services/session';

jest.mock('@react-native-async-storage/async-storage', () => ({
  __esModule: true,
  default: {
    getItem: jest.fn(async () => null),
    setItem: jest.fn(async () => undefined),
    removeItem: jest.fn(async () => undefined),
  },
}));

const mockReplace = jest.fn();
const mockPush = jest.fn();
let mockParams: Record<string, string> = {};
const mockVisits = new Set<(next: (n: number) => number) => void>();
const comeBack = () => act(async () => { mockVisits.forEach((again) => again((n) => n + 1)); });
jest.mock('expo-router', () => ({
  useFocusEffect: (effect: () => void) => {
    const { useEffect, useState } = require('react');
    const [visit, setVisit] = useState(0);
    useEffect(() => { mockVisits.add(setVisit); return () => { mockVisits.delete(setVisit); }; }, []);
    useEffect(effect, [effect, visit]);
  },
  useRouter: () => ({ replace: mockReplace, push: mockPush }),
  useLocalSearchParams: () => mockParams,
}));

let mockPermission: { granted: boolean } | null = { granted: true };
const mockRequestPermission = jest.fn(async () => ({ granted: false }));
jest.mock('react-native-safe-area-context', () => ({ useSafeAreaInsets: () => ({ top: 0, bottom: 0, left: 0, right: 0 }) }));
jest.mock('../services/sounds', () => ({ playSound: jest.fn() }));
let mockOnScan: ((e: { data: string }) => void) | undefined;
jest.mock('expo-camera', () => {
  const { View } = require('react-native');
  const ReactModule = require('react');
  return {
    useCameraPermissions: () => [mockPermission, mockRequestPermission],
    CameraView: (props: any) => {
      mockOnScan = props.onBarcodeScanned;
      return ReactModule.createElement(View, { testID: 'camera-view' });
    },
  };
});

jest.mock('../services/api', () => ({
  listItems: jest.fn(),
  getItem: jest.fn(),
  listCustomers: jest.fn(),
  createSaleOrder: jest.fn(),
  undoSaleOrder: jest.fn(),
  getMe: jest.fn(),
  updateProfile: jest.fn(),
  getLastSale: jest.fn(),
  resolveBarcode: jest.fn(async (code: string) => ({ code, matched_by: null, rule_name: null, item: null })),
  linkBarcode: jest.fn(async (id: string, code: string) => ({ code, inventory_item_id: id })),
}));

const ITEM = {
  id: 'item-1', name: 'Jordan 1 Retro High', category: 'Sneakers', sku: 'AJ1-001', upc: '012345678905',
  buy_price: '150.00', expected_sell_price: '340.00', status: 'in_stock', quantity: 6,
  custom_attributes: {}, source: 'manual',
};
const ITEM2 = {
  id: 'item-2', name: 'Sony WH-1000XM5', category: 'Electronics', sku: 'SONY-1', upc: null,
  buy_price: '120.00', expected_sell_price: '210.00', status: 'in_stock', quantity: 3,
  custom_attributes: {}, source: 'manual',
};
const SIZED = {
  id: 'item-3', name: 'Dunk Low Panda', category: 'Sneakers', sku: 'DD1391', upc: null,
  buy_price: '90.00', expected_sell_price: '120.00', status: 'in_stock', quantity: 3,
  custom_attributes: { variants: [{ size: '9', quantity: 1 }, { size: '10.5', quantity: 2 }, { size: '12', quantity: 0 }] },
  source: 'manual',
};

const ORDER = { order_id: 'order-1', gross_amount: '550.00', fee_amount: '0.00', net_amount: '550.00', transactions: [] };

async function ready() {
  const screen = render(<QuickSaleScreen />);
  await screen.findByText('Jordan 1 Retro High');
  return screen;
}

/** Tap an item and let its last sale price load, like it does for a person. */
async function pick(screen: Awaited<ReturnType<typeof ready>>, name = 'Jordan 1 Retro High') {
  await act(async () => { fireEvent.press(screen.getByText(name)); });
}

describe('QuickSaleScreen (checkout)', () => {
  beforeEach(() => {
    replaceSession('seller');
    jest.clearAllMocks();
    mockParams = {};
    mockPermission = { granted: true };
    jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    jest.spyOn(Share, 'share').mockResolvedValue({ action: 'sharedAction' } as any);
    (apiMock.listItems as jest.Mock).mockResolvedValue({ items: [ITEM, ITEM2, SIZED], total: 3, page: 1, per_page: 100, pages: 1 });
    (apiMock.getItem as jest.Mock).mockResolvedValue(ITEM2);
    (apiMock.listCustomers as jest.Mock).mockResolvedValue([]);
    (apiMock.createSaleOrder as jest.Mock).mockResolvedValue(ORDER);
    (apiMock.getMe as jest.Mock).mockResolvedValue({ business_name: 'Kicks Co', sales_tax_rate: null });
    (apiMock.updateProfile as jest.Mock).mockResolvedValue({});
    (apiMock.getLastSale as jest.Mock).mockResolvedValue(null);
  });

  afterEach(() => jest.restoreAllMocks());

  it('has no duplicate in-page title (the nav header says Quick Sale)', async () => {
    const screen = await ready();
    expect(screen.queryByText('Quick Sale')).toBeNull();
  });

  it('toggles Con Mode for instant checkout', async () => {
    const { isConMode, resetConModeForTests } = require('../services/conMode');
    resetConModeForTests();
    const workMode = require('../services/workMode');
    const real = workMode.useWorkMode;
    const inMode = (id: string, chosen: boolean) => jest.spyOn(workMode, 'useWorkMode').mockImplementation(() => {
      const now = real();
      return { ...now, chosen, mode: { ...now.mode, id } };
    });
    for (const [id, chosen, shown] of [['store', true, false], ['reseller', true, true], ['everyday', false, true]] as const) {
      const spy = inMode(id, chosen);
      const each = render(<QuickSaleScreen />);
      expect(!!each.queryByTestId('con-mode-toggle')).toBe(shown);
      each.unmount();
      spy.mockRestore();
    }
    require('../services/conMode').setConMode(true);
    const screen = render(<QuickSaleScreen />);
    expect(await screen.findByText('Con Mode on')).toBeTruthy();
    fireEvent.press(screen.getByTestId('con-mode-toggle'));
    expect(isConMode()).toBe(false);
    resetConModeForTests();
  });

  it('logs the whole cart as ONE order and shows a shareable receipt', async () => {
    const screen = await ready();
    await pick(screen);
    await pick(screen, 'Sony WH-1000XM5');
    fireEvent.press(screen.getByLabelText('Remove Sony WH-1000XM5'));
    fireEvent.press(screen.getByLabelText('Add Sony WH-1000XM5'));
    await waitFor(() => expect(screen.getByText(/Cart · 2 items/)).toBeTruthy());

    await act(async () => { fireEvent.press(screen.getByText(/Log Sale/)); }); // the sale, then the new stock counts
    await waitFor(() => expect(apiMock.createSaleOrder).toHaveBeenCalledTimes(1));
    expect(apiMock.createSaleOrder).toHaveBeenCalledWith({
      lines: [
        { item_id: 'item-1', quantity: 1, unit_price: '340.00' },
        { item_id: 'item-2', quantity: 1, unit_price: '210.00' },
      ],
      method: 'cash',
      fee_amount: '0.00',
      notes: undefined,
      client_request_id: expect.any(String),
    });
    await screen.findByText('Sale complete');
    fireEvent.press(screen.getByText('Share receipt'));
    await waitFor(() => expect(Share.share).toHaveBeenCalled());
    const message = (Share.share as jest.Mock).mock.calls[0][0].message as string;
    expect(message).toContain('Kicks Co');
    expect(message).toContain('Total  $550.00');
    expect(message).toContain('Paid Cash  $550.00');

    await act(async () => { fireEvent.press(screen.getByText('Done')); });
    expect(mockReplace).toHaveBeenCalledWith('/(tabs)/dashboard');
  });

  it('pre-fills the fee from where it sold, and keeps a typed fee', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByText('eBay'));
    await waitFor(() => expect(screen.getByLabelText('Fee amount').props.value).toBe('46.64'));
    fireEvent.changeText(screen.getByLabelText('Fee amount'), '40');
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(apiMock.createSaleOrder).toHaveBeenCalledWith(
      expect.objectContaining({ fee_amount: '40.00' }),
    ));
  });

  it('starts a new sale from the receipt', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByText(/Log Sale/));
    await screen.findByText('Sale complete');
    fireEvent.press(screen.getByText('New sale'));
    await waitFor(() => expect(screen.queryByText(/Cart ·/)).toBeNull());
    expect(apiMock.listItems).toHaveBeenCalledTimes(2);
  });

  it('clears the previous customer and restores the saved tax and cash defaults', async () => {
    (apiMock.getMe as jest.Mock).mockResolvedValue({ business_name: null, sales_tax_rate: '6' });
    (apiMock.listCustomers as jest.Mock).mockResolvedValue([{ id: 'buyer-1', name: 'Test Buyer' }]);
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByText('Pick customer'));
    fireEvent.press(await screen.findByLabelText('Pick Test Buyer'));
    fireEvent.changeText(screen.getByLabelText('Sales tax rate'), '9');
    fireEvent.press(screen.getByLabelText('Pay with Card'));
    fireEvent.press(screen.getByText(/Log Sale/));
    await screen.findByText('Sale complete');
    expect(apiMock.createSaleOrder).toHaveBeenLastCalledWith(expect.objectContaining({
      customer_id: 'buyer-1', tax_rate: '9', method: 'card',
    }));
    fireEvent.press(screen.getByText('New sale'));
    fireEvent.press(await screen.findByText('Jordan 1 Retro High'));
    expect(screen.queryByText('Test Buyer')).toBeNull();
    expect(screen.getByLabelText('Sales tax rate').props.value).toBe('6');
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(apiMock.createSaleOrder).toHaveBeenCalledTimes(2));
    const nextOrder = (apiMock.createSaleOrder as jest.Mock).mock.calls[1][0];
    expect(nextOrder).toMatchObject({ tax_rate: '6', method: 'cash' });
    expect(nextOrder).not.toHaveProperty('customer_id');
  });

  it('adjusts line quantity and applies card + fee', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByLabelText('Increase Jordan 1 Retro High'));
    fireEvent.press(screen.getByLabelText('Increase Jordan 1 Retro High'));
    fireEvent.press(screen.getByLabelText('Decrease Jordan 1 Retro High'));
    fireEvent.press(screen.getByLabelText('Pay with Card'));
    fireEvent.changeText(screen.getByLabelText('Fee amount'), '5');
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() =>
      expect(apiMock.createSaleOrder).toHaveBeenCalledWith(
        expect.objectContaining({ method: 'card', fee_amount: '5.00', lines: [{ item_id: 'item-1', quantity: 2, unit_price: '340.00' }] }),
      ),
    );
  });

  it('offers the other methods as chips', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByText('PayPal'));
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(apiMock.createSaleOrder).toHaveBeenCalledWith(expect.objectContaining({ method: 'paypal' })));
  });

  it('lets the seller haggle the price per line', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.changeText(screen.getByLabelText('Sale price for Jordan 1 Retro High'), '300');
    expect(screen.getByText(/Log Sale · \$300\.00/)).toBeTruthy();
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() =>
      expect(apiMock.createSaleOrder).toHaveBeenCalledWith(
        expect.objectContaining({ lines: [{ item_id: 'item-1', quantity: 1, unit_price: '300.00' }] }),
      ),
    );
  });

  it('haggles with one tap: -$5, -$10, -10%, back to list', async () => {
    const screen = await ready();
    await pick(screen);
    const price = () => screen.getByLabelText('Sale price for Jordan 1 Retro High').props.value;
    fireEvent.press(screen.getByLabelText('-$10 on Jordan 1 Retro High'));
    expect(price()).toBe('330.00');
    fireEvent.press(screen.getByLabelText('-$5 on Jordan 1 Retro High'));
    expect(price()).toBe('325.00');
    fireEvent.press(screen.getByLabelText('-10% on Jordan 1 Retro High'));
    expect(price()).toBe('293.00');
    fireEvent.press(screen.getByLabelText('List on Jordan 1 Retro High'));
    expect(price()).toBe('340.00');
  });

  it('undoes a cash sale right after it is logged', async () => {
    (apiMock.createSaleOrder as jest.Mock).mockResolvedValue({ ...ORDER, transactions: [{ id: 't1' }] });
    (apiMock.undoSaleOrder as jest.Mock).mockRejectedValueOnce(new Error('server busy')).mockResolvedValue({});
    const pressConfirm = () => {
      const buttons = (Alert.alert as jest.Mock).mock.calls.at(-1)[2];
      return buttons.find((b: { text: string }) => b.text === 'Undo sale').onPress();
    };
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByText(/Log Sale/));
    await screen.findByText('Sale complete');

    fireEvent.press(screen.getByTestId('undo-sale'));
    await act(async () => { await pressConfirm(); });
    expect(Alert.alert).toHaveBeenLastCalledWith("Couldn't undo", 'server busy');

    fireEvent.press(screen.getByTestId('undo-sale'));
    await act(async () => { await pressConfirm(); });
    expect(apiMock.undoSaleOrder).toHaveBeenLastCalledWith(ORDER.order_id);
    expect(Alert.alert).toHaveBeenLastCalledWith('Sale undone', 'Items are back in stock.');
    await waitFor(() => expect(screen.queryByText('Sale complete')).toBeNull());
  });

  it('says nothing about an undo that finishes after the account changed', async () => {
    let finish!: (value: object) => void;
    (apiMock.createSaleOrder as jest.Mock).mockResolvedValue({ ...ORDER, transactions: [{ id: 'a1' }, { id: 'a2' }] });
    (apiMock.undoSaleOrder as jest.Mock).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const screen = await ready();
    await pick(screen);
    await act(async () => { fireEvent.press(screen.getByText(/Log Sale/)); }); // the sale, then the new stock counts
    await screen.findByText('Sale complete');
    fireEvent.press(screen.getByTestId('undo-sale'));
    const buttons = (Alert.alert as jest.Mock).mock.calls.at(-1)[2];
    let undo!: Promise<void>;
    await act(async () => { undo = buttons.find((button: { text: string }) => button.text === 'Undo sale').onPress(); });
    act(() => replaceSession('other-seller'));
    await act(async () => { finish({}); await undo; });
    expect(apiMock.undoSaleOrder).toHaveBeenCalledTimes(1);
    expect(Alert.alert).not.toHaveBeenCalledWith('Sale undone', expect.any(String));
  });

  it('applies a dollar or percent discount and validates it', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.changeText(screen.getByLabelText('Discount'), '400');
    expect(screen.getByText("The discount can't be more than the subtotal.")).toBeTruthy();
    fireEvent.press(screen.getByText(/Log Sale/));
    expect(Alert.alert).toHaveBeenLastCalledWith('Check the discount', "The discount can't be more than the subtotal.");

    fireEvent.changeText(screen.getByLabelText('Discount'), '40');
    expect(screen.getByText(/Log Sale · \$300\.00/)).toBeTruthy();
    fireEvent.press(screen.getByLabelText('Discount in percent'));
    fireEvent.changeText(screen.getByLabelText('Discount'), '10');
    expect(screen.getByText(/Log Sale · \$306\.00/)).toBeTruthy();
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(apiMock.createSaleOrder).toHaveBeenCalledWith(expect.objectContaining({ discount_percent: '10' })));

    fireEvent.press(screen.getByText('New sale'));
    fireEvent.press(await screen.findByText('Jordan 1 Retro High'));
    fireEvent.press(screen.getByLabelText('Discount in dollars'));
    fireEvent.changeText(screen.getByLabelText('Discount'), '40');
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(apiMock.createSaleOrder).toHaveBeenLastCalledWith(expect.objectContaining({ discount_amount: '40.00' })));
  });

  it('charges sales tax from the seller default and can save a new default', async () => {
    (apiMock.getMe as jest.Mock).mockResolvedValue({ business_name: null, sales_tax_rate: '6.625' });
    const screen = await ready();
    await pick(screen);
    await waitFor(() => expect(screen.getByText(/Log Sale · \$362\.53/)).toBeTruthy());
    expect(screen.getByText('Tax (6.625%)')).toBeTruthy();

    fireEvent.changeText(screen.getByLabelText('Sales tax rate'), '7');
    fireEvent.press(screen.getByText('Use 7% for every sale'));
    await waitFor(() => expect(apiMock.updateProfile).toHaveBeenCalledWith({ sales_tax_rate: '7' }));
    await waitFor(() => expect(screen.queryByText('Use 7% for every sale')).toBeNull());

    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(apiMock.createSaleOrder).toHaveBeenCalledWith(expect.objectContaining({ tax_rate: '7' })));
  });

  it('reports a failed default-tax save and can turn tax off per sale', async () => {
    (apiMock.updateProfile as jest.Mock).mockRejectedValueOnce(new Error('offline'));
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByLabelText('Charge sales tax'));
    fireEvent.changeText(screen.getByLabelText('Sales tax rate'), '5');
    expect(screen.getByText(/Log Sale · \$357\.00/)).toBeTruthy();
    fireEvent.press(screen.getByText('Use 5% for every sale'));
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith("Couldn't save", 'offline'));
    fireEvent.press(screen.getByLabelText('Charge sales tax'));
    expect(screen.getByText(/Log Sale · \$340\.00/)).toBeTruthy();
  });

  it('shows what the item last sold for and charges that price on tap', async () => {
    (apiMock.getLastSale as jest.Mock).mockResolvedValue({
      unit_price: '310.00', sold_at: new Date(Date.now() - 12 * 86_400_000).toISOString(), quantity: 1, match: 'same_sku',
    });
    const screen = await ready();
    await pick(screen);
    await screen.findByTestId('last-sold');
    expect(screen.getByText(/12d ago \(same product\)/)).toBeTruthy();
    fireEvent.press(screen.getByTestId('last-sold'));
    expect(screen.getByText(/Log Sale · \$310\.00/)).toBeTruthy();
    expect(apiMock.getLastSale).toHaveBeenCalledTimes(1);
  });

  it('cash + card: typing the cash fills the card with the rest', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByLabelText('Split payment'));
    expect(screen.getByLabelText('Payment 1 amount').props.value).toBe('');
    expect(screen.getByLabelText('Payment 2 amount').props.value).toBe('340.00');
    fireEvent.changeText(screen.getByLabelText('Payment 1 amount'), '200');
    expect(screen.getByLabelText('Payment 2 amount').props.value).toBe('140.00');
    expect(screen.getByText('Paid in full · $340.00')).toBeTruthy();
    // Editing the card side balances the cash side too.
    fireEvent.changeText(screen.getByLabelText('Payment 2 amount'), '40');
    expect(screen.getByLabelText('Payment 1 amount').props.value).toBe('300.00');
    fireEvent.changeText(screen.getByLabelText('Payment 1 amount'), '200');
    fireEvent.press(screen.getByLabelText('Payment 2 Venmo'));
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() =>
      expect(apiMock.createSaleOrder).toHaveBeenCalledWith(expect.objectContaining({
        payments: [{ method: 'cash', amount: '200.00' }, { method: 'venmo', amount: '140.00' }],
      })),
    );
    expect((apiMock.createSaleOrder as jest.Mock).mock.calls[0][0].method).toBeUndefined();
    await screen.findByText('Paid · Venmo');
  });

  it('adds and removes split rows and flags overpayment', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByLabelText('Split payment'));
    fireEvent.changeText(screen.getByLabelText('Payment 1 amount'), '300');
    fireEvent.changeText(screen.getByLabelText('Payment 2 amount'), '20');
    // Two payments always balance; with a third, the seller balances them.
    expect(screen.getByLabelText('Payment 1 amount').props.value).toBe('320.00');
    fireEvent.press(screen.getByLabelText('Add payment'));
    // Already paid in full, so the new payment starts empty.
    expect(screen.getByLabelText('Payment 3 amount').props.value).toBe('');
    fireEvent.changeText(screen.getByLabelText('Payment 3 amount'), '60');
    expect(screen.getByText('$60.00 over the total')).toBeTruthy();
    fireEvent.press(screen.getByText(/Log Sale/));
    expect(Alert.alert).toHaveBeenLastCalledWith('Payments don\'t add up', expect.stringContaining('$60.00 over'));
    fireEvent.press(screen.getByLabelText('Remove payment 3'));
    expect(screen.queryByLabelText('Payment 3 amount')).toBeNull();
    fireEvent.press(screen.getByLabelText('Remove payment 2'));
    expect(screen.queryByLabelText('Payment 1 amount')).toBeNull();
    fireEvent.press(screen.getByLabelText('Split payment'));
    fireEvent.press(screen.getByText('One payment'));
    expect(screen.getByLabelText('Pay with Cash')).toBeTruthy();
  });

  it('requires a size for items with size variants and sends it', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByText('Dunk Low Panda'));
    fireEvent.press(screen.getByText(/Log Sale/));
    expect(Alert.alert).toHaveBeenLastCalledWith('Pick a size', 'Choose which size of Dunk Low Panda you sold.');
    fireEvent.press(screen.getByLabelText('Size 10.5, 2 in stock'));
    fireEvent.press(screen.getByLabelText('Increase Dunk Low Panda'));
    fireEvent.press(screen.getByLabelText('Increase Dunk Low Panda')); // capped at 2 for size 10.5
    fireEvent.press(screen.getByLabelText('Size 9, 1 in stock')); // qty clamps to 1
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() =>
      expect(apiMock.createSaleOrder).toHaveBeenCalledWith(expect.objectContaining({
        lines: [{ item_id: 'item-3', quantity: 1, unit_price: '120.00', size: '9' }],
      })),
    );
    await screen.findByText('Size 9 · 1 x $120.00');
  });

  it('sells multiple sizes of the same item with independent prices and stock caps', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByText('Dunk Low Panda'));
    fireEvent.press(screen.getByLabelText('Size 9, 1 in stock'));
    fireEvent.press(screen.getByText('Add another size'));
    fireEvent.press(screen.getByLabelText('Increase Dunk Low Panda, size 9'));
    fireEvent.press(screen.getByLabelText('Increase Dunk Low Panda, size 10.5'));
    fireEvent.press(screen.getByLabelText('Increase Dunk Low Panda, size 10.5'));
    fireEvent.changeText(screen.getByLabelText('Sale price for Dunk Low Panda, size 10.5'), '110');
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(apiMock.createSaleOrder).toHaveBeenCalledWith(expect.objectContaining({
      lines: [
        { item_id: 'item-3', quantity: 1, unit_price: '120.00', size: '9' },
        { item_id: 'item-3', quantity: 2, unit_price: '110.00', size: '10.5' },
      ],
    })));
    await screen.findByText('Sale complete');
  });

  it('scans a Resqlo price-label QR straight into the cart', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    await waitFor(() => expect(mockOnScan).toBeDefined());
    // The server resolves a label QR whose item isn't in the loaded list.
    (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: 'x', matched_by: 'label', rule_name: null, item: ITEM2 });
    await act(async () => mockOnScan!({ data: 'resqlo:item:item-2' }));
    expect(screen.getByText(/Cart · 1 item/)).toBeTruthy();
    // A tag for a pair not in the loaded list is fetched; sold-out pairs are refused.
    (apiMock.getItem as jest.Mock).mockResolvedValueOnce({ ...ITEM2, id: 'abcdef12-0000', quantity: 0 });
    await act(async () => mockOnScan!({ data: 'RESQLO:ITEM:abcdef12-0000' }));
    expect(screen.getByText(/Not in stock: RESQLO:ITEM/)).toBeTruthy();
    (apiMock.getItem as jest.Mock).mockRejectedValueOnce(new Error('404'));
    await act(async () => mockOnScan!({ data: 'resqlo:item:abcdef12-9999' }));
    (apiMock.getItem as jest.Mock).mockResolvedValueOnce({ ...ITEM2, id: 'abcdef12-1111', name: 'Tagged pair' });
    await act(async () => mockOnScan!({ data: 'resqlo:item:abcdef12-1111' }));
    expect(screen.getByText(/Added Tagged pair/)).toBeTruthy();
  });

  it('scans a barcode to add the item, and explains unknown codes', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    await waitFor(() => expect(mockOnScan).toBeDefined());
    // Asked in full every time: the items on screen are one page, another could own the same code.
    (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: '12345678905', matched_by: 'upc', rule_name: null, item: ITEM });
    await act(async () => mockOnScan!({ data: '12345678905' }));
    expect(screen.getByText(/Cart · 1 item/)).toBeTruthy();

    // The scanner stays open; the same box read twice in a row is added once.
    expect(screen.getByTestId('scan-note')).toBeTruthy();
    await act(async () => mockOnScan!({ data: '12345678905' }));
    expect(screen.getByText(/Cart · 1 item/)).toBeTruthy();

    // An unknown store code opens the link sheet instead of a dead end.
    await act(async () => mockOnScan!({ data: 'STORE-999' }));
    expect(apiMock.resolveBarcode).toHaveBeenLastCalledWith('STORE-999');
    expect(screen.getByTestId('unknown-barcode-sheet')).toBeTruthy();
    expect(screen.getByText('STORE-999')).toBeTruthy();
    const linkButton = await screen.findByLabelText('Link to Sony WH-1000XM5');
    await act(async () => fireEvent.press(linkButton));
    expect(apiMock.linkBarcode).toHaveBeenCalledWith('item-2', 'STORE-999', false);
    expect(screen.queryByTestId('unknown-barcode-sheet')).toBeNull();
    expect(screen.getByText('Linked and added Sony WH-1000XM5')).toBeTruthy();
    expect(screen.getByText(/Cart · 2 items/)).toBeTruthy();
    expect(Alert.alert).not.toHaveBeenCalled();
  });

  it('adds what the server says a code is, and routes unknown codes to add or rules', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    await waitFor(() => expect(mockOnScan).toBeDefined());
    // This item is on screen with that SKU, but the code belongs to the other one.
    (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: 'sony-1', matched_by: 'linked', rule_name: null, item: ITEM });
    await act(async () => mockOnScan!({ data: 'sony-1' }));
    expect(screen.getByLabelText('Remove Jordan 1 Retro High from cart')).toBeTruthy();

    await act(async () => mockOnScan!({ data: 'TAG-1' }));
    fireEvent.press(await screen.findByText('Add as new item'));
    expect(mockPush).toHaveBeenCalledWith({ pathname: '/inventory/add', params: { upc: 'TAG-1' } });

    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    await act(async () => mockOnScan!({ data: 'TAG-2' }));
    fireEvent.press(await screen.findByText('Make a rule for codes like this'));
    expect(mockPush).toHaveBeenCalledWith({ pathname: '/settings/barcode-rules', params: { sample: 'TAG-2' } });

    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    await act(async () => mockOnScan!({ data: 'TAG-3' }));
    fireEvent.press(await screen.findByText('Skip'));
    expect(screen.queryByTestId('unknown-barcode-sheet')).toBeNull();
  });

  it('a size label adds that exact size, never a guess, and stops at what is in stock', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    // The style code alone matches a loaded item with sizes: the server decides, and asks.
    (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: 'DD1391-10.5', matched_by: 'linked', rule_name: null, item: SIZED, size: '10.5' });
    await act(async () => mockOnScan!({ data: 'DD1391-10.5' }));
    expect(apiMock.resolveBarcode).toHaveBeenCalledWith('DD1391-10.5');
    expect(screen.getByText('Added Dunk Low Panda · Size 10.5')).toBeTruthy();
    (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: 'DD1391-10.5', matched_by: 'linked', rule_name: null, item: SIZED, size: '10.5' });
    await act(async () => mockOnScan!({ data: 'dd1391-10.5 ' }));
    expect(screen.getByText('Added Dunk Low Panda · Size 10.5 · 2 in cart')).toBeTruthy();
    (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: 'DD1391-10.5', matched_by: 'linked', rule_name: null, item: SIZED, size: '10.5' });
    await act(async () => mockOnScan!({ data: 'DD1391-10.5' }));
    expect(screen.getByText('You only have 2 of size 10.5, already in the cart')).toBeTruthy();
    (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: 'DD1391-12', matched_by: 'linked', rule_name: null, item: SIZED, size: '12' });
    await act(async () => mockOnScan!({ data: 'DD1391-12' }));
    expect(screen.getByText('Size 12 is sold out: Dunk Low Panda')).toBeTruthy();
    (apiMock.createSaleOrder as jest.Mock).mockResolvedValueOnce(ORDER);
    await act(async () => { fireEvent.press(screen.getByText(/Log Sale/)); });
    expect((apiMock.createSaleOrder as jest.Mock).mock.calls[0][0].lines).toEqual([
      { item_id: 'item-3', quantity: 2, unit_price: '120.00', size: '10.5' },
    ]);
  });

  it('scanning single stickers sells those exact ones, each once', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    const scan = async (unit: string, unit_problem: string | null = null) => {
      (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: unit, matched_by: 'unit', rule_name: null, item: SIZED, size: '10.5', unit, unit_problem });
      await act(async () => mockOnScan!({ data: unit }));
    };
    await scan('RSN-000005', 'RSN-000005 was already sold on Dec 3.');
    expect(screen.getByText('RSN-000005 was already sold on Dec 3.')).toBeTruthy();
    await scan('RSN-000001');
    await scan('RSN-000002');
    await scan('rsn-000001'.toUpperCase());
    expect(screen.getByText('RSN-000001 is already in the cart')).toBeTruthy();
    (apiMock.createSaleOrder as jest.Mock).mockResolvedValueOnce(ORDER);
    await act(async () => { fireEvent.press(screen.getByText(/Log Sale/)); });
    expect((apiMock.createSaleOrder as jest.Mock).mock.calls[0][0].lines).toEqual([
      { item_id: 'item-3', quantity: 2, unit_price: '120.00', size: '10.5', units: ['RSN-000001', 'RSN-000002'] },
    ]);
  });

  it('opens with the exact size from a scan', async () => {
    mockParams = { add: 'item-3', size: '10.5' };
    (apiMock.getItem as jest.Mock).mockResolvedValue(SIZED);
    const screen = await ready();
    await waitFor(() => expect(screen.getByLabelText('Remove Dunk Low Panda from cart')).toBeTruthy());
  });

  it('finds scanned items on the server when not loaded, and survives lookup errors', async () => {
    const FAR = { ...ITEM2, id: 'item-9', name: 'Far Item', upc: '777' };
    const screen = await ready();
    (apiMock.resolveBarcode as jest.Mock).mockResolvedValueOnce({ code: '777', matched_by: 'upc', rule_name: null, item: FAR });
    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    await act(async () => mockOnScan!({ data: '777' }));
    expect(screen.getByLabelText('Remove Far Item from cart')).toBeTruthy();

    // Offline: resolve fails, fall back to the UPC list, and say so plainly.
    (apiMock.resolveBarcode as jest.Mock).mockRejectedValueOnce(new Error('offline'));
    (apiMock.listItems as jest.Mock).mockRejectedValueOnce(new Error('down'));
    await act(async () => mockOnScan!({ data: '555' }));
    expect(screen.getByText("Not found offline: 555. Scan again when you're back online to link it.")).toBeTruthy();

    (apiMock.resolveBarcode as jest.Mock).mockRejectedValueOnce(new Error('offline'));
    (apiMock.listItems as jest.Mock).mockResolvedValueOnce({ items: [{ ...FAR, id: 'item-10', name: 'Cached Item' }] });
    await act(async () => mockOnScan!({ data: '556' }));
    expect(screen.getByLabelText('Remove Cached Item from cart')).toBeTruthy();
  });

  it('asks for camera permission before scanning', async () => {
    mockPermission = { granted: false };
    const screen = await ready();
    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Camera needed', expect.any(String)));
    mockRequestPermission.mockResolvedValueOnce({ granted: true });
    fireEvent.press(screen.getByLabelText('Scan barcode to add'));
    await waitFor(() => expect(screen.getByTestId('camera-view')).toBeTruthy());
  });

  it('prefills the cart from a "sell this" link outside the first page', async () => {
    mockParams = { add: 'item-1001' };
    (apiMock.getItem as jest.Mock).mockResolvedValue({ ...ITEM2, id: 'item-1001', name: 'Older stock' });
    const screen = await ready();
    await waitFor(() => expect(screen.getByLabelText('Remove Older stock from cart')).toBeTruthy());
    expect(apiMock.getItem).toHaveBeenCalledWith('item-1001');
  });

  it('rejects a fee larger than the sale', async () => {
    const screen = await ready();
    await pick(screen);
    fireEvent.changeText(screen.getByLabelText('Fee amount'), '999');
    fireEvent.press(screen.getByText(/Log Sale/));
    expect(Alert.alert).toHaveBeenLastCalledWith('Check the fee', "The fee can't be more than the sale total.");
    expect(apiMock.createSaleOrder).not.toHaveBeenCalled();
  });

  it('says when the order was saved offline', async () => {
    (apiMock.createSaleOrder as jest.Mock).mockResolvedValueOnce({ ...ORDER, pending: true });
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByText(/Log Sale/));
    await screen.findByText('Sale saved offline');
  });

  it('blocks logging with an empty cart', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByText(/Log Sale/));
    expect(Alert.alert).toHaveBeenLastCalledWith('No items selected', 'Tap items above to add them to this sale.');
    expect(apiMock.createSaleOrder).not.toHaveBeenCalled();
  });

  it('reports inventory load failures and filters by search', async () => {
    (apiMock.listItems as jest.Mock).mockRejectedValueOnce(new Error('offline'));
    const failed = render(<QuickSaleScreen />);
    await failed.findByText("Couldn't load your stock. Try again.");
    expect(failed.queryByText("Table's empty — add stock to start a sale.")).toBeNull();
    fireEvent.press(failed.getByText('Try loading stock again'));
    await failed.findByText('Jordan 1 Retro High');
    expect(failed.queryByText("Couldn't load your stock. Try again.")).toBeNull();
    failed.unmount();

    const screen = await ready();
    (apiMock.listItems as jest.Mock)
      .mockResolvedValueOnce({ items: [ITEM2], pages: 1 })
      .mockResolvedValueOnce({ items: [], pages: 0 });
    fireEvent.changeText(screen.getByLabelText('Search sale inventory'), 'sony');
    expect(screen.queryByText('Jordan 1 Retro High')).toBeNull();
    expect(await screen.findByText('Sony WH-1000XM5')).toBeTruthy();
    expect(apiMock.listItems).toHaveBeenLastCalledWith({ perPage: 12, availableOnly: true, q: 'sony' });
    fireEvent.changeText(screen.getByLabelText('Search sale inventory'), 'zzz');
    expect(await screen.findByText('No sellable items match that search.')).toBeTruthy();
    fireEvent.press(screen.getByText('Clear search'));
    expect(await screen.findByText('Jordan 1 Retro High')).toBeTruthy();
    expect(screen.getByLabelText('Search sale inventory').props.value).toBe('');
  });

  it('shows prices changed on another page, in the list and the cart, but keeps a typed one', async () => {
    (apiMock.getMe as jest.Mock).mockResolvedValue({ business_name: null, sales_tax_rate: '6' });
    const screen = await ready();
    await pick(screen);
    await pick(screen, 'Sony WH-1000XM5');
    fireEvent.changeText(screen.getByLabelText('Sale price for Sony WH-1000XM5'), '200');
    const now = [{ ...ITEM, expected_sell_price: '400.00' }, { ...ITEM2, expected_sell_price: '250.00' }];
    (apiMock.listItems as jest.Mock).mockResolvedValue({ items: now, pages: 1 });
    (apiMock.getItem as jest.Mock).mockImplementation(async (id: string) => now.find((i) => i.id === id));
    await comeBack();
    await waitFor(() => expect(screen.getByLabelText('Sale price for Jordan 1 Retro High').props.value).toBe('400.00'));
    expect(screen.getByLabelText('Sale price for Sony WH-1000XM5').props.value).toBe('200');
    // No signal on the way back: the cart stays as it was.
    (apiMock.getItem as jest.Mock).mockRejectedValue(new Error('offline'));
    (apiMock.getMe as jest.Mock).mockRejectedValue(new Error('offline'));
    await comeBack();
    expect(screen.getByLabelText('Sale price for Jordan 1 Retro High').props.value).toBe('400.00');
  });

  it('loads later pages and retries a page without clearing earlier stock', async () => {
    const FAR = { ...ITEM2, id: 'item-1001', name: 'Older stock' };
    (apiMock.listItems as jest.Mock)
      .mockResolvedValueOnce({ items: [ITEM], pages: 2 })
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ items: [FAR], pages: 2 });
    const screen = await ready();
    fireEvent.press(screen.getByText('Show more stock'));
    fireEvent.press(await screen.findByText('Retry loading more stock'));
    expect(screen.getByText('Jordan 1 Retro High')).toBeTruthy();
    await screen.findByText('Older stock');
    expect(apiMock.listItems).toHaveBeenLastCalledWith({ perPage: 12, availableOnly: true, page: 2 });
  });

  it('ignores an earlier inventory search that resolves after the latest one', async () => {
    const FAR = { ...ITEM2, id: 'item-1001', name: 'Older stock' };
    let resolveEarlier!: (value: unknown) => void;
    const screen = await ready();
    (apiMock.listItems as jest.Mock)
      .mockImplementationOnce(() => new Promise((resolve) => { resolveEarlier = resolve; }))
      .mockResolvedValueOnce({ items: [FAR], pages: 1 });
    fireEvent.changeText(screen.getByLabelText('Search sale inventory'), 'first search');
    await waitFor(() => expect(resolveEarlier).toBeDefined());
    fireEvent.changeText(screen.getByLabelText('Search sale inventory'), 'Older stock');
    await screen.findByText('Older stock');
    await act(async () => resolveEarlier({ items: [ITEM], pages: 1 }));
    expect(screen.queryByText('Jordan 1 Retro High')).toBeNull();
    expect(screen.getByText('Older stock')).toBeTruthy();
  });

  it('offers Add stock when inventory is genuinely empty', async () => {
    (apiMock.listItems as jest.Mock).mockResolvedValueOnce({ items: [], total: 0 });
    const screen = render(<QuickSaleScreen />);
    await screen.findByText("Table's empty — add stock to start a sale.");
    expect(screen.queryByText('No sellable items match that search.')).toBeNull();
    fireEvent.press(screen.getByRole('button', { name: 'Add inventory' }));
    expect(mockPush).toHaveBeenCalledWith('/inventory/scan');
  });

  it('shows a named loading state without empty-state actions while pending', async () => {
    let resolve!: (value: unknown) => void;
    (apiMock.listItems as jest.Mock).mockReturnValueOnce(new Promise(done => { resolve = done; }));
    const screen = render(<QuickSaleScreen />);
    expect(screen.getByLabelText('Loading sellable inventory')).toBeTruthy();
    expect(screen.queryByText("Table's empty — add stock to start a sale.")).toBeNull();
    await waitFor(() => expect(resolve).toBeDefined());
    await act(async () => resolve({ items: [ITEM] }));
    expect(screen.queryByLabelText('Loading sellable inventory')).toBeNull();
    expect(screen.getByText('Jordan 1 Retro High')).toBeTruthy();
  });

  it('reports transaction failures', async () => {
    (apiMock.createSaleOrder as jest.Mock).mockRejectedValueOnce(new Error('payment down'));
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Sale failed', 'payment down'));
  });

  it('reuses the sale key for an unchanged retry and changes it for an edited order', async () => {
    (apiMock.createSaleOrder as jest.Mock)
      .mockRejectedValueOnce(new Error('response lost'))
      .mockRejectedValueOnce(new Error('try again'));
    const screen = await ready();
    await pick(screen);
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Sale failed', 'response lost'));
    fireEvent.press(screen.getByText(/Log Sale/));
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Sale failed', 'try again'));
    fireEvent.changeText(screen.getByLabelText('Sale price for Jordan 1 Retro High'), '300');
    fireEvent.press(screen.getByText(/Log Sale/));
    await screen.findByText('Sale complete');

    const [first, retry, edited] = (apiMock.createSaleOrder as jest.Mock).mock.calls.map(([payload]) => payload);
    expect(first.client_request_id).toEqual(expect.any(String));
    expect(retry).toEqual(first);
    expect(edited.client_request_id).not.toEqual(first.client_request_id);
    expect(edited.lines[0].unit_price).toBe('300.00');
  });

  it('opens the end-of-show summary', async () => {
    const screen = await ready();
    fireEvent.press(screen.getByText('End-of-show summary'));
    expect(mockPush).toHaveBeenCalledWith('/settings/show-summary');
  });
});
