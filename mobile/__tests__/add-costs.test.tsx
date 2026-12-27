import React from 'react';
import { Alert } from 'react-native';
import { fireEvent, render, waitFor } from '@testing-library/react-native';
import * as apiMock from '../services/api';
import AddCostsScreen, { parseCost } from '../app/(tabs)/inventory/add-costs';

const mockParams: { field?: string } = {};
jest.mock('expo-router', () => ({
  useLocalSearchParams: () => mockParams,
  useRouter: () => ({ back: jest.fn(), push: jest.fn() }),
  useFocusEffect: (cb: () => void) => { const R = require('react'); R.useEffect(cb, [cb]); },
}));
jest.mock('../services/api', () => ({ listItems: jest.fn(), updateItem: jest.fn() }));

const item = (id: string, name: string) => ({ id, name, expected_sell_price: '50.00', buy_price: null });

beforeEach(() => {
  delete mockParams.field;
  jest.clearAllMocks();
  jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
});

it('parses costs', () => {
  expect(parseCost('$1,250.50')).toBe(1250.5);
  expect(parseCost('')).toBeNull();
  expect(parseCost('-1')).toBeNull();
  expect(parseCost('abc')).toBeNull();
});

it('saves decimal commas and grouped selling prices without changing their value', async () => {
  mockParams.field = 'price';
  const amounts = ['12,50', '1,250', '1,250.50', '1.250,50'];
  const items = amounts.map((_, i) => ({ id: String(i), name: 'Sun kite ' + i, expected_sell_price: null }));
  (apiMock.listItems as jest.Mock).mockResolvedValueOnce({ items, total: 4 }).mockResolvedValue({ items: [], total: 0 });
  const screen = render(<AddCostsScreen />);
  await screen.findByText('Sun kite 0');
  items.forEach((row, i) => fireEvent.changeText(screen.getByLabelText('Price for ' + row.name), amounts[i]));
  fireEvent.press(screen.getByText('Save 4 prices'));
  await screen.findByText('Every item has a price.');
  expect((apiMock.updateItem as jest.Mock).mock.calls).toEqual(
    ['12.5', '1250', '1250.5', '1250.5'].map((value, i) => [String(i), { expected_sell_price: value }]),
  );
});

it('shows where to correct an unclear price even when it is the only entry', async () => {
  mockParams.field = 'price';
  (apiMock.listItems as jest.Mock).mockResolvedValue({ items: [{ id: 'a', name: 'Pine kite' }], total: 1 });
  const screen = render(<AddCostsScreen />);
  fireEvent.changeText(await screen.findByLabelText('Price for Pine kite'), '1,2,50');
  expect(screen.getByText(/Check the price for Pine kite/)).toBeTruthy();
  expect(screen.getByText('Save 0 prices')).toBeDisabled();
  expect(apiMock.updateItem).not.toHaveBeenCalled();
});

it('lists items missing a cost and saves only filled rows, with use-for-all', async () => {
  (apiMock.listItems as jest.Mock)
    .mockResolvedValueOnce({ items: [item('a', 'Tee'), item('b', 'Lamp'), item('c', 'Mug')], total: 3 })
    .mockResolvedValue({ items: [], total: 0 });
  (apiMock.updateItem as jest.Mock).mockResolvedValue({});
  const screen = render(<AddCostsScreen />);
  await screen.findByText('Tee');
  expect(apiMock.listItems).toHaveBeenCalledWith({ page: 1, perPage: 100, missingCost: true });
  fireEvent.changeText(screen.getByLabelText('Cost for Tee'), '5');
  fireEvent.press(screen.getByText('Use this cost for all blank items'));
  fireEvent.changeText(screen.getByLabelText('Cost for Mug'), '');
  fireEvent.press(screen.getByText('Save 2 costs'));
  await waitFor(() => expect(apiMock.updateItem).toHaveBeenCalledTimes(2));
  expect(apiMock.updateItem).toHaveBeenCalledWith('a', { buy_price: '5' });
  expect(apiMock.updateItem).toHaveBeenCalledWith('b', { buy_price: '5' });
  await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('Saved', expect.stringContaining('2 items')));
  await screen.findByText('Every item has a cost. Profit is accurate.');
});

const priceQuery = { page: 1, perPage: 100, missingPrice: true, availableOnly: true };

it('skips priced pages and bulk fills only missing prices on older servers', async () => {
  mockParams.field = 'price';
  const priced = Array.from({ length: 100 }, (_, i) => item(String(i), 'Painted bowl ' + i));
  const blank = ['Copper kite', 'Glass kite'].map(name => ({ id: name, name, expected_sell_price: null }));
  (apiMock.listItems as jest.Mock)
    .mockResolvedValueOnce({ items: priced, total: 103 })
    .mockResolvedValueOnce({ items: [...blank, { ...item('z', 'Tin kite'), expected_sell_price: '0' }], total: 103 })
    .mockResolvedValue({ items: [], total: 0 });
  (apiMock.updateItem as jest.Mock).mockResolvedValue({});
  const screen = render(<AddCostsScreen />);
  await waitFor(() => expect(apiMock.listItems).toHaveBeenCalledWith({ ...priceQuery, page: 2 }));
  fireEvent.changeText(await screen.findByLabelText('Price for Copper kite'), '7');
  expect(screen.queryByText('Painted bowl 0')).toBeNull();
  expect(screen.queryByText('Tin kite')).toBeNull();
  fireEvent.press(screen.getByText('Use this price for all blank items'));
  fireEvent.press(screen.getByText('Save 2 prices'));
  await screen.findByText('Every item has a price.');
  expect((apiMock.updateItem as jest.Mock).mock.calls).toEqual(blank.map(row => [row.id, { expected_sell_price: '7' }]));
});

it('locks drafts and all fill actions during a pending save', async () => {
  mockParams.field = 'price';
  const items = ['Amber spool', 'Silver spool'].map(name => ({
    id: name, name, expected_sell_price: null, estimate: { value: '16' },
  }));
  (apiMock.listItems as jest.Mock).mockResolvedValue({ items, total: 2 });
  (apiMock.updateItem as jest.Mock).mockReturnValueOnce(new Promise(() => {}));
  const screen = render(<AddCostsScreen />);
  fireEvent.changeText(await screen.findByLabelText('Price for Amber spool'), '8');
  fireEvent.press(screen.getByText('Save 1 price'));
  for (const row of items) {
    expect(screen.getByLabelText('Price for ' + row.name)).toBeDisabled();
    expect(screen.getByLabelText(new RegExp('Use .* for ' + row.name))).toBeDisabled();
  }
  expect(screen.getByText('Fill all with estimates')).toBeDisabled();
  expect(screen.getByText('Use this price for all blank items')).toBeDisabled();
});

it('opens the price link and saves only the entered selling price', async () => {
  mockParams.field = 'price';
  (apiMock.listItems as jest.Mock)
    .mockResolvedValueOnce({ items: ['a', 'b'].map(id => ({ id, name: id, expected_sell_price: null })), total: 2 })
    .mockResolvedValue({ items: [], total: 0 });
  (apiMock.updateItem as jest.Mock).mockResolvedValue({});
  const screen = render(<AddCostsScreen />);
  fireEvent.changeText(await screen.findByLabelText('Price for a'), '12.50');
  expect(apiMock.listItems).toHaveBeenCalledWith(priceQuery);
  fireEvent.press(screen.getByText('Save 1 price'));
  await screen.findByText('Every item has a price.');
  expect(apiMock.updateItem).toHaveBeenCalledTimes(1);
  expect(apiMock.updateItem).toHaveBeenCalledWith('a', { expected_sell_price: '12.5' });
});

it('reloads each tab and clears drafts even for the same item', async () => {
  (apiMock.listItems as jest.Mock).mockResolvedValue({ items: [{ id: 'a', name: 'Tee' }], total: 1 });
  const screen = render(<AddCostsScreen />);
  fireEvent.changeText(await screen.findByLabelText('Cost for Tee'), '5');
  fireEvent.press(screen.getByText('Sells for'));
  expect(await screen.findByLabelText('Price for Tee')).toHaveDisplayValue('');
  expect(apiMock.listItems).toHaveBeenNthCalledWith(2, priceQuery);
  fireEvent.changeText(screen.getByLabelText('Price for Tee'), '9');
  fireEvent.press(screen.getByText('What I paid'));
  expect(await screen.findByLabelText('Cost for Tee')).toHaveDisplayValue('');
  expect(apiMock.listItems).toHaveBeenNthCalledWith(3, { page: 1, perPage: 100, missingCost: true });
});

it('blocks saving invalid amounts', async () => {
  (apiMock.listItems as jest.Mock).mockResolvedValue({ items: [item('a', 'Tee'), item('b', 'Lamp')], total: 2 });
  const screen = render(<AddCostsScreen />);
  await screen.findByText('Tee');
  fireEvent.changeText(screen.getByLabelText('Cost for Tee'), '5');
  fireEvent.changeText(screen.getByLabelText('Cost for Lamp'), 'abc');
  fireEvent.press(screen.getByText('Save 1 cost'));
  expect(Alert.alert).toHaveBeenCalledWith('Check the costs', "1 cost isn't a valid amount.");
  expect(apiMock.updateItem).not.toHaveBeenCalled();
});
