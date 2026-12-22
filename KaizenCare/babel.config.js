module.exports = {
  presets: [
    [
      'module:@react-native/babel-preset',
      { jsxRuntime: 'automatic', jsxImportSource: 'nativewind' },
    ],
    'nativewind/babel',
  ],
};
