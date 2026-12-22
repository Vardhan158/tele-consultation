import axios, { InternalAxiosRequestConfig, AxiosResponse } from 'axios';
import { Platform } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';

export const API_BASE_URL =
  process.env.EXPO_PUBLIC_API_URL ||
  process.env.API_BASE_URL ||
  'https://tele-consultation.onrender.com';

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 45000,
  headers: {
    'Content-Type': 'application/json',
  },
});

apiClient.interceptors.request.use(
  async (config: InternalAxiosRequestConfig) => {
    try {
      const token = await AsyncStorage.getItem('kaizen_auth_token');
      if (token) {
        config.headers.Authorization = `Bearer ${token}`;
      }
    } catch (error) {
      console.error('Error retrieving auth token from storage', error);
    }
    return config;
  },
  (error: unknown) => Promise.reject(error),
);

function validationMessage(detail: unknown): string | undefined {
  if (typeof detail === 'string') {
    return detail.trim() || undefined;
  }
  if (Array.isArray(detail)) {
    const messages = detail
      .filter(issue => issue && typeof issue.msg === 'string')
      .map(issue => {
        const field = Array.isArray(issue.loc)
          ? issue.loc.slice(1).join(' ').replace(/_/g, ' ')
          : '';
        return field ? `${field}: ${issue.msg}` : issue.msg;
      });
    return messages.length ? messages.join('\n') : undefined;
  }
}

apiClient.interceptors.response.use(
  (response: AxiosResponse) => response,
  (error: any) => {
    const message =
      validationMessage(error.response?.data?.detail) ||
      validationMessage(error.response?.data?.message) ||
      (error.code === 'ECONNABORTED'
        ? 'Request timed out. The server is waking up from cold start; please retry.'
        : null) ||
      error.message ||
      'An unexpected error occurred.';
    return Promise.reject(new Error(message));
  },
);
