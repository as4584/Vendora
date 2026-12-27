/** Using a barcode the seller already has: scan it, or type it. */
import React from 'react';
import { act, fireEvent, render } from '@testing-library/react-native';
import { OwnCodeSheet } from '../components/OwnCodeSheet';

jest.mock('expo-router', () => ({ useFocusEffect: jest.fn() }));
let mockGranted = false;
const mockAsk = jest.fn(async () => ({ granted: mockGranted }));
let mockRead: ((e: { data: string }) => void) | undefined;
jest.mock('expo-camera', () => ({
  useCameraPermissions: () => [{ granted: false }, mockAsk],
  CameraView: (props: { onBarcodeScanned: (e: { data: string }) => void }) => { mockRead = props.onBarcodeScanned; return null; },
}));

test('reads a code with the camera, says why a save failed, then saves and closes', async () => {
  const save = jest.fn().mockRejectedValueOnce(new Error('That code already belongs to Other.')).mockResolvedValue(undefined);
  const close = jest.fn();
  const s = render(<OwnCodeSheet title="Code for size 9" onSave={save} onClose={close} />);
  expect(s.queryByText('Use this code')).toBeNull();
  await act(async () => { fireEvent.press(s.getByText('Scan its barcode')); });
  expect(s.getByText('Allow the camera in Settings, or type the code.')).toBeTruthy();
  mockGranted = true;
  await act(async () => { fireEvent.press(s.getByText('Scan its barcode')); });
  expect(s.getByText('Point at the barcode')).toBeTruthy();
  act(() => mockRead!({ data: '0049000028911' }));
  expect(s.getByLabelText('Your code').props.value).toBe('0049000028911');
  await act(async () => { fireEvent.press(s.getByText('Use this code')); });
  expect(s.getByText('That code already belongs to Other.')).toBeTruthy();
  expect(close).not.toHaveBeenCalled();
  await act(async () => { fireEvent.press(s.getByText('Use this code')); });
  expect(save).toHaveBeenLastCalledWith('0049000028911');
  expect(close).toHaveBeenCalled();
  fireEvent.press(s.getByText('Cancel'));
});
