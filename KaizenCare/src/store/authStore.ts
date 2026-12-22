import { create } from 'zustand';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { apiClient } from '../api/client';
import { UserProfile } from '../types';

interface AuthState {
  token: string | null;
  user: UserProfile | null;
  isLoading: boolean;
  setAuth: (token: string, user: UserProfile) => Promise<void>;
  logout: () => Promise<void>;
  loadStoredAuth: () => Promise<void>;
  updateProfile: (profile: Partial<UserProfile>) => void;
}

export const useAuthStore = create<AuthState>(set => ({
  token: null,
  user: null,
  isLoading: true,
  setAuth: async (token: string, user: UserProfile) => {
    await AsyncStorage.setItem('kaizen_auth_token', token);
    set({ token, user, isLoading: false });
  },
  logout: async () => {
    await AsyncStorage.removeItem('kaizen_auth_token');
    set({ token: null, user: null, isLoading: false });
  },
  loadStoredAuth: async () => {
    try {
      set({ isLoading: true });
      const token = await AsyncStorage.getItem('kaizen_auth_token');
      if (token) {
        const response = await apiClient.get('/patient/profile', {
          headers: { Authorization: `Bearer ${token}` },
        });
        set({ token, user: response.data, isLoading: false });
      } else {
        set({ token: null, user: null, isLoading: false });
      }
    } catch {
      set({ token: null, user: null, isLoading: false });
    }
  },
  updateProfile: (updatedFields: Partial<UserProfile>) =>
    set((state: AuthState) => ({
      user: state.user ? { ...state.user, ...updatedFields } : null,
    })),
}));
