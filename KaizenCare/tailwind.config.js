/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["./App.{js,jsx,ts,tsx}", "./src/**/*.{js,jsx,ts,tsx}"],
  presets: [require("nativewind/preset")],
  theme: {
    extend: {
      fontFamily: {
        poppins: ['Poppins-Regular'],
        'poppins-medium': ['Poppins-Medium'],
        'poppins-semibold': ['Poppins-SemiBold'],
        'poppins-bold': ['Poppins-Bold'],
      },
      colors: {
        primary: {
          DEFAULT: '#295255',
          50: '#f0f5f7',
          500: '#295255',
          600: '#234446',
          700: '#1d3739',
        },
        secondary: {
          DEFAULT: '#577877',
        },
        appBg: {
          DEFAULT: '#F0F5F7',
        },
        darkText: {
          DEFAULT: '#162623',
        },
      },
    },
  },
  plugins: [],
};
