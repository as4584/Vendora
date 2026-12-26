// Its own file: reloading modules here would give the scanner tests a second copy of React.
let mockNative: unknown = null;
const mockViewManager = jest.fn(() => 'LiveView');
jest.mock('expo-modules-core', () => ({
  ...jest.requireActual('expo-modules-core'),
  requireOptionalNativeModule: () => mockNative,
  requireNativeViewManager: () => mockViewManager(),
}));

describe('label-reader native wrapper', () => {
  function load(native: unknown) {
    mockNative = native;
    mockViewManager.mockClear();
    let mod!: typeof import('../modules/label-reader');
    jest.isolateModules(() => { mod = require('../modules/label-reader'); });
    return { mod, viewManager: mockViewManager };
  }

  it('reports nothing available without the native module', async () => {
    const { mod } = load(null);
    expect(mod.isLabelReaderAvailable()).toBe(false);
    expect(await mod.readLabelText('file:///x.jpg')).toEqual([]);
    expect(await mod.isLiveScanAvailable()).toBe(false);
    expect(mod.getLiveScannerView()).toBeNull();
  });

  it('asks the native module and caches the view', async () => {
    const native = {
      isAvailable: true,
      recognize: jest.fn(async () => ['US 10']),
      isLiveScanAvailable: jest.fn(async () => true),
    };
    const { mod, viewManager } = load(native);
    expect(mod.isLabelReaderAvailable()).toBe(true);
    expect(await mod.readLabelText('file:///x.jpg')).toEqual(['US 10']);
    expect(await mod.isLiveScanAvailable()).toBe(true);
    expect(mod.getLiveScannerView()).toBe('LiveView');
    expect(mod.getLiveScannerView()).toBe('LiveView');
    expect(viewManager).toHaveBeenCalledTimes(1);
    native.isLiveScanAvailable.mockRejectedValueOnce(new Error('boom'));
    expect(await mod.isLiveScanAvailable()).toBe(false);
  });
});
