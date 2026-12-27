import React from 'react';
import { existsSync } from 'fs';
import { join } from 'path';
import { act, fireEvent, render, renderHook, waitFor } from '@testing-library/react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { features } from '../config/features';
import { modes, wording } from '../config/modes';
import { replaceSession } from '../services/session';
import { useWorkMode } from '../services/workMode';
import { HomeTools } from '../components/ModePicker';
import MoreScreen from '../app/(tabs)/more';

const mockPush = jest.fn();
jest.mock('expo-router', () => ({ useRouter: () => ({ push: mockPush }) }));
jest.mock('../services/api', () => ({ isCatalogAdmin: jest.fn(async () => true) }));

jest.mock('@react-native-async-storage/async-storage', () => ({
  getItem: jest.fn(async () => null),
  setItem: jest.fn(async () => undefined),
}));

it('keeps four valid shortcuts and the expected vocabulary in every mode', () => {
  const ids = new Set(features.map(tool => tool.id));
  expect(ids.size).toBe(features.length);
  for (const tool of features) {
    const route = join(__dirname, '../app/(tabs)', tool.route.split('?')[0]);
    expect([route + '.tsx', join(route, 'index.tsx')].some(path => existsSync(path))).toBe(true);
  }
  expect(modes.map(mode => mode.id)).toEqual(['everyday', 'store', 'reseller', 'warehouse']);
  for (const mode of modes) {
    expect(new Set(mode.home).size).toBe(4);
    for (const id of [...mode.home, ...mode.more]) expect(ids.has(id)).toBe(true);
    expect(mode.words).toEqual(mode.id === 'reseller'
      ? { one: 'pair', many: 'pairs', box: 'box' }
      : { one: 'item', many: 'items', box: 'package' });
  }
});

it('isolates shortcuts across modes and signed-in accounts', async () => {
  replaceSession('first');
  const { result } = renderHook(useWorkMode);
  await waitFor(() => expect(result.current.ready).toBe(true));
  expect(result.current.mode.id).toBe('everyday');
  act(() => result.current.choose('reseller'));
  act(() => result.current.toggle('labels'));
  expect(result.current.home[0]).toBe('labels');
  expect(AsyncStorage.setItem).toHaveBeenCalledWith('resqlo.mode.v1.first',
    JSON.stringify({ mode: 'reseller', pins: { reseller: ['labels'] } }));
  act(() => result.current.choose('warehouse'));
  expect(result.current.pins).toEqual([]);
  act(() => result.current.choose('reseller'));
  act(() => { replaceSession('second'); });
  await waitFor(() => expect(result.current.ready).toBe(true));
  expect(result.current.mode.id).toBe('everyday');
  expect(result.current.pins).toEqual([]);
  act(() => { replaceSession('first'); });
  expect(result.current.pins).toEqual(['labels']);
});

it('discards damaged shortcuts while preserving a valid choice', async () => {
  replaceSession('damaged');
  (AsyncStorage.getItem as jest.Mock).mockResolvedValueOnce(JSON.stringify({
    mode: 'store', pins: { store: ['missing', 'missing'] },
  }));
  const { result } = renderHook(useWorkMode);
  await waitFor(() => expect(result.current.ready).toBe(true));
  expect(result.current.mode.id).toBe('store');
  expect(result.current.home).toEqual(modes[1].home);
});

it('switches on Home and finds every authorized destination in each mode', async () => {
  replaceSession('navigation');
  const screen = render(<><HomeTools /><MoreScreen /></>);
  await screen.findByText('Catalog Admin');
  const search = screen.getByPlaceholderText('Find a tool');
  let current: string = modes[0].label;
  for (const mode of modes) {
    fireEvent.press(screen.getByLabelText('Mode: ' + current));
    fireEvent.press(screen.getAllByLabelText(mode.label).at(-1)!);
    current = mode.label;
    expect(screen.getByLabelText('Mode: ' + current)).toBeTruthy();
    for (const tool of features) {
      expect(screen.getAllByLabelText('Add to Home: ' + tool.label).length).toBeGreaterThan(0);
    }
    for (const tool of features) {
      fireEvent.changeText(search, tool.label);
      fireEvent.press(screen.getAllByText(tool.label).at(-1)!);
      expect(mockPush).toHaveBeenLastCalledWith(tool.route);
    }
    fireEvent.changeText(search, '');
  }
});

it('defaults safely after bad JSON and ignores a late read for another user', async () => {
  let finish!: (value: string) => void;
  (AsyncStorage.getItem as jest.Mock).mockReturnValueOnce(new Promise<string>(resolve => { finish = resolve; }))
    .mockResolvedValueOnce('{bad json');
  replaceSession('slow');
  const { result } = renderHook(useWorkMode);
  act(() => { replaceSession('broken'); });
  await waitFor(() => expect(result.current.ready).toBe(true));
  await act(async () => finish(JSON.stringify({ mode: 'reseller' })));
  expect(result.current.mode.id).toBe('everyday');
  expect(result.current.chosen).toBe(false);
  expect(wording('Add a pair', result.current.mode.words)).toBe('Add an item');
  act(() => { replaceSession('slow'); });
  expect(result.current.mode.id).toBe('reseller');
  expect(wording('Add a pair', result.current.mode.words)).toBe('Add a pair');
});

it('opens a Home shortcut, removes a pin, closes the picker and survives a full phone', async () => {
  replaceSession('shortcuts');
  (AsyncStorage.setItem as jest.Mock).mockRejectedValue(new Error('disk full'));
  const screen = render(<><HomeTools /><MoreScreen /></>);
  await waitFor(() => expect(screen.getByLabelText('Mode: Everyday').props.accessibilityState.disabled).toBe(false));
  fireEvent.press(screen.getByLabelText('Sell'));
  expect(mockPush).toHaveBeenLastCalledWith('/inventory/sale');
  fireEvent.press(screen.getByLabelText('Add to Home: Labels'));
  expect(screen.getAllByLabelText('Labels')).toHaveLength(2);
  fireEvent.press(screen.getByLabelText('Remove from Home: Labels'));
  expect(screen.getAllByLabelText('Labels')).toHaveLength(1);
  fireEvent.press(screen.getByLabelText('Mode: Everyday'));
  fireEvent.press(screen.getByLabelText('Close'));
  expect(screen.queryByLabelText('Warehouse')).toBeNull();
});
