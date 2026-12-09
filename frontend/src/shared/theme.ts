// Original frontend Ant Design theme, MIT licensed.
export function initializeLightTheme(): void {
  document.documentElement.classList.remove('dark')
  document.documentElement.style.colorScheme = 'light'
  try {
    localStorage.removeItem('zhiheng-color-scheme')
  } catch {
    // Restricted storage must not prevent the fixed light interface from loading.
  }
}
export const componentSize = 'middle'

const sharedComponents = {
  Button: {
    borderRadius: 6,
    controlHeight: 36,
    fontWeight: 400
  },
  Card: {
    borderRadiusLG: 8,
    boxShadowTertiary: 'none'
  },
  Drawer: {
    paddingLG: 20
  },
  Input: {
    borderRadius: 6,
    controlHeight: 36
  },
  Menu: {
    borderRadius: 6,
    controlHeight: 34
  },
  Table: {
    colorBorderSecondary: '#ECEEF3',
    colorFillAlter: '#F5F6FA',
    colorFillContent: '#F7F5FF',
    colorTextHeading: '#434958',
    fontWeightStrong: 600
  }
}

export const lightTheme = {
  token: {
    colorPrimary: '#5547DB',
    colorPrimaryHover: '#5E51E0',
    colorPrimaryActive: '#4638BD',
    colorLink: '#5547DB',
    colorLinkHover: '#4638BD',
    colorInfo: '#1890FF',
    colorSuccess: '#52C41A',
    colorWarning: '#FAAD14',
    colorError: '#FF4D4F',
    colorBgLayout: '#F5F6FA',
    colorBgContainer: '#FFFFFF',
    colorBgElevated: '#FFFFFF',
    colorBorder: '#D6DAE4',
    colorBorderSecondary: '#ECEEF3',
    colorText: '#242733',
    colorTextSecondary: '#526075',
    colorTextTertiary: '#616C80',
    colorTextPlaceholder: '#616C80',
    borderRadius: 6,
    borderRadiusLG: 8,
    controlHeight: 36,
    fontFamily: 'var(--workspace-font-family)',
    fontFamilyCode: 'var(--workspace-font-mono)',
    fontSize: 14,
    lineHeight: 1.5
  },
  components: sharedComponents
}
