import React from 'react';

interface GlassCardProps {
  children: React.ReactNode;
  className?: string;
  hover?: boolean;
  accent?: 'none' | 'cyan' | 'violet';
}

export const GlassCard: React.FC<GlassCardProps> = ({
  children,
  className = '',
  hover = false,
  accent = 'none',
}) => {
  const accentClass =
    accent === 'cyan'
      ? 'neon-border-cyan'
      : accent === 'violet'
        ? 'neon-border-violet'
        : '';

  return (
    <div
      className={`glass-panel rounded-xl ${hover ? 'glass-panel-hover' : ''} ${accentClass} ${className}`}
    >
      {children}
    </div>
  );
};
